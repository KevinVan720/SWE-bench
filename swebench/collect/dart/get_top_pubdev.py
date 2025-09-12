#!/usr/bin/env python3

import os
import json
import argparse
import time
import logging
from typing import Optional

import requests
from bs4 import BeautifulSoup
from ghapi.core import GhApi


PUBDEV_SEARCH_API = "https://pub.dev/api/search"


def fetch_pubdev_packages(limit: int, query: str = "", sort: str = "like") -> list[dict]:
    """
    Fetch top pub.dev packages using the public search API.

    Args:
        limit (int): Maximum number of packages to return
        query (str): Optional search query
        sort (str): Sorting key. Common values: 'like', 'popularity', 'points'

    Returns:
        list of {package, score}
    """
    results: list[dict] = []
    page = 1
    page_size = 100
    logging.info(f"Fetching pub.dev packages (limit={limit}, query='{query}', sort='{sort}')")
    while len(results) < limit:
        params = {
            "q": query,
            "sort": sort,
            "page": page,
        }
        logging.info(f"Requesting pub.dev search page={page}")

        # Robust request with backoff and 429 handling
        attempts = 0
        backoff = 1.0
        data = None
        while attempts < 6:
            attempts += 1
            try:
                resp = requests.get(PUBDEV_SEARCH_API, params=params, timeout=30)
                # Handle explicit 429 with Retry-After
                if resp.status_code == 429:
                    retry_after = resp.headers.get("Retry-After")
                    delay = float(retry_after) if retry_after and retry_after.isdigit() else max(backoff, 2.0)
                    logging.warning(f"pub.dev 429 Too Many Requests on page={page}; sleeping {delay:.1f}s (attempt {attempts})")
                    time.sleep(delay)
                    backoff = min(backoff * 2.0, 30.0)
                    continue
                if 500 <= resp.status_code < 600:
                    logging.warning(f"pub.dev {resp.status_code} on page={page}; sleeping {backoff:.1f}s (attempt {attempts})")
                    time.sleep(backoff)
                    backoff = min(backoff * 2.0, 30.0)
                    continue
                resp.raise_for_status()
                data = resp.json()
                break
            except requests.exceptions.RequestException as e:
                logging.warning(f"pub.dev request failed on page={page}: {e}; sleeping {backoff:.1f}s (attempt {attempts})")
                time.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)
        if data is None:
            logging.error(f"Failed to fetch pub.dev page={page} after {attempts} attempts; stopping.")
            break
        # Results contain only package name + score; details are fetched separately
        packages = data.get("packages", [])
        if not packages:
            break
        results.extend(packages)
        logging.info(f"Retrieved {len(packages)} packages on page {page} (total={len(results)})")
        page += 1
        # Be polite (pub.dev rate limits between ~3-5rps); keep well under
        time.sleep(0.6)
    return results[:limit]


def fetch_pubdev_package_page(package_name: str) -> str:
    url = f"https://pub.dev/packages/{package_name}"
    resp = requests.get(url, timeout=30)
    resp.raise_for_status()
    return resp.text


def extract_github_url_from_pubdev_html(html: str) -> Optional[str]:
    soup = BeautifulSoup(html, "html.parser")
    # Look for Repository/Homepage/Source links
    # Links are in the sidebar with data-ga-click labels or within the metadata list
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        text = a.get_text(" ", strip=True).lower()
        if "github.com" in href.lower() and any(k in text for k in ["source", "code", "homepage", "repository", "repo"]):
            return href
    # Fallback: any GitHub link on the page
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if "github.com" in href.lower():
            return href
    return None


def normalize_github_repo_url(url: str) -> Optional[tuple[str, str]]:
    # Accept forms like https://github.com/owner/repo, possibly with trailing parts
    if "github.com" not in url:
        return None
    parts = url.split("github.com/")[-1].split("/")
    if len(parts) < 2:
        return None
    owner, name = parts[0], parts[1]
    # Strip .git suffix and fragments
    name = name.split("#")[0].split("?")[0].replace(".git", "")
    return owner, name


def main(max_repos: int, output: str, query: str, sort: str):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    gh_token = os.environ.get("GITHUB_TOKEN")
    if not gh_token:
        raise ValueError("Please set the GITHUB_TOKEN environment variable.")
    api = GhApi(token=gh_token)

    logging.info("Starting pub.dev collection")
    packages = fetch_pubdev_packages(limit=max_repos, query=query, sort=sort)
    logging.info(f"Collected package list (count={len(packages)})")

    # Determine write mode and whether to skip existing URLs
    content = None
    access_type = "w"
    if os.path.exists(output):
        with open(output) as fp_:
            content = fp_.read()
            access_type = "a"

    with open(output, access_type) as fp_:
        for idx, pkg in enumerate(packages):
            package_name = pkg.get("package") or pkg.get("packageName") or ""
            if not package_name:
                continue

            try:
                logging.info(f"[{idx}] Fetching package page for '{package_name}'")
                html = fetch_pubdev_package_page(package_name)
            except Exception as e:
                logging.warning(f"[{idx}] Failed to fetch page for '{package_name}': {e}")
                continue

            github_url = extract_github_url_from_pubdev_html(html)
            logging.info(f"[{idx}] github_url={'none' if not github_url else github_url}")
            if content is not None and github_url and github_url in content:
                logging.info(f"[{idx}] Skipping duplicate github URL for '{package_name}'")
                continue

            stars_count, pulls_count = None, None
            if github_url:
                owner_repo = normalize_github_repo_url(github_url)
                if owner_repo:
                    owner, name = owner_repo
                    try:
                        logging.info(f"[{idx}] Querying GitHub API for {owner}/{name}")
                        repo = api.repos.get(owner, name)
                        stars_count = int(repo["stargazers_count"]) if "stargazers_count" in repo else None
                        issues = api.issues.list_for_repo(owner, name)
                        pulls_count = int(issues[0]["number"]) if issues else None
                        logging.info(f"[{idx}] Stars={stars_count} PullsTopNumber={pulls_count}")
                    except Exception as e:
                        logging.warning(f"[{idx}] GitHub API lookup failed for {owner}/{name}: {e}")

            print(
                json.dumps(
                    {
                        "rank": idx,
                        "name": package_name,
                        "pubdev": f"https://pub.dev/packages/{package_name}",
                        "github": github_url,
                        "stars": stars_count,
                        "pulls": pulls_count,
                    }
                ),
                file=fp_,
                flush=True,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--max-repos", type=int, default=5000, help="Maximum number of packages to fetch",
    )
    parser.add_argument(
        "--output", type=str, default="pubdev_rankings.jsonl", help="Output JSONL file path",
    )
    parser.add_argument(
        "--query", type=str, default="", help="Optional pub.dev search query (e.g., flutter)",
    )
    parser.add_argument(
        "--sort", type=str, default="like", help="Sort key: like | popularity | points",
    )
    args = parser.parse_args()
    main(args.max_repos, args.output, args.query, args.sort)


