#!/usr/bin/env python3
"""
git-byline: Generate a GitHub-style contribution chart based on lines of code added per day.

This tool fetches all repos owned by a GitHub user, clones them locally,
and generates a heatmap visualization of daily lines of code contributions.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import requests


def get_gh_token():
    """Try to get GitHub token from gh CLI."""
    try:
        result = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=10
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass
    return None


def get_gh_user():
    """Try to get GitHub username from gh CLI."""
    try:
        result = subprocess.run(
            ["gh", "api", "user", "--jq", ".login"],
            capture_output=True,
            text=True,
            timeout=10
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass
    return None


def get_env_config():
    """Get configuration from environment variables or gh CLI."""
    token = os.environ.get("GITHUB_TOKEN")
    user = os.environ.get("GITHUB_USER")

    # Fallback to gh CLI if env vars not set
    if not token:
        token = get_gh_token()
        if token:
            print("Using token from gh CLI")

    if not user:
        user = get_gh_user()
        if user:
            print(f"Using username from gh CLI: {user}")

    return token, user


def fetch_repos(token: str, user: str, include_repos: Optional[list] = None,
                exclude_repos: Optional[list] = None) -> list:
    """
    Fetch all repos owned by the user using the GitHub API.

    Args:
        token: GitHub personal access token
        user: GitHub username
        include_repos: Optional list of repo names to include (if set, only these are processed)
        exclude_repos: Optional list of repo names to exclude

    Returns:
        List of repository dictionaries
    """
    repos = []
    page = 1
    per_page = 100

    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github.v3+json"
    }

    print(f"Fetching repositories for user: {user}")

    while True:
        url = f"https://api.github.com/user/repos?affiliation=owner&per_page={per_page}&page={page}"
        response = requests.get(url, headers=headers)

        if response.status_code != 200:
            print(f"Error fetching repos: {response.status_code} - {response.text}")
            sys.exit(1)

        batch = response.json()
        if not batch:
            break

        repos.extend(batch)
        page += 1

    # Filter by include list if specified
    if include_repos:
        repos = [r for r in repos if r["name"] in include_repos]

    # Filter by exclude list if specified
    if exclude_repos:
        repos = [r for r in repos if r["name"] not in exclude_repos]

    print(f"Found {len(repos)} repositories to process")
    return repos


def clone_repo(repo: dict, token: str, clone_dir: Path) -> tuple[str, Optional[Path], Optional[str]]:
    """
    Clone a repository using bare and blob filter for speed.

    Args:
        repo: Repository dictionary from GitHub API
        token: GitHub token for authentication
        clone_dir: Directory to clone into

    Returns:
        Tuple of (repo_name, path to cloned repo or None, error message or None)
    """
    repo_name = repo["name"]
    clone_url = repo["clone_url"]

    # Insert token into URL for private repos
    # https://github.com/user/repo.git -> https://token@github.com/user/repo.git
    auth_url = clone_url.replace("https://", f"https://{quote(token, safe='')}@")

    repo_path = clone_dir / repo_name

    try:
        result = subprocess.run(
            [
                "git", "clone",
                "--bare",
                auth_url,
                str(repo_path)
            ],
            capture_output=True,
            text=True,
            timeout=300  # 5 minute timeout
        )

        if result.returncode != 0:
            return (repo_name, None, result.stderr.strip())

        return (repo_name, repo_path, None)
    except subprocess.TimeoutExpired:
        return (repo_name, None, "TIMEOUT")
    except Exception as e:
        return (repo_name, None, str(e))


def clone_repos_parallel(repos: list, token: str, clone_dir: Path, max_workers: int = 8) -> list[Path]:
    """
    Clone all repositories in parallel.

    Args:
        repos: List of repository dictionaries
        token: GitHub token
        clone_dir: Directory to clone into
        max_workers: Maximum number of parallel clones

    Returns:
        List of paths to successfully cloned repos
    """
    cloned_paths = []
    total = len(repos)

    print(f"Cloning {total} repositories in parallel (max {max_workers} workers)...")

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(clone_repo, repo, token, clone_dir): repo
            for repo in repos
        }

        completed = 0
        for future in as_completed(futures):
            completed += 1
            repo_name, repo_path, error = future.result()

            if repo_path:
                print(f"  [{completed}/{total}] {repo_name}: OK")
                cloned_paths.append(repo_path)
            else:
                print(f"  [{completed}/{total}] {repo_name}: FAILED - {error}")

    print(f"Successfully cloned {len(cloned_paths)}/{total} repositories")
    return cloned_paths


def extract_loc_data(repo_path: Path, start_date: Optional[str] = None,
                     end_date: Optional[str] = None) -> dict:
    """
    Extract lines of code added per day from a git repository.

    Args:
        repo_path: Path to the bare git repository
        start_date: Optional start date filter (YYYY-MM-DD)
        end_date: Optional end date filter (YYYY-MM-DD)

    Returns:
        Dictionary mapping dates to lines added
    """
    loc_data = defaultdict(int)

    # Build git log command
    cmd = [
        "git", "-C", str(repo_path),
        "log", "--all",
        "--format=>>>%ad",
        "--date=short",
        "--numstat"
    ]

    # Add date filters if specified
    if start_date:
        cmd.append(f"--since={start_date}")
    if end_date:
        cmd.append(f"--until={end_date}")

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)

        if result.returncode != 0:
            return loc_data

        current_date = None

        for line in result.stdout.split("\n"):
            line = line.strip()

            if line.startswith(">>>"):
                # New commit marker with date
                current_date = line[3:]
            elif line and current_date:
                # numstat line: additions<tab>deletions<tab>filename
                parts = line.split("\t")
                if len(parts) >= 3:
                    additions = parts[0]
                    # Skip binary files (shown as -)
                    if additions != "-":
                        try:
                            loc_data[current_date] += int(additions)
                        except ValueError:
                            pass

        return dict(loc_data)
    except subprocess.TimeoutExpired:
        return {}
    except Exception:
        return {}


def extract_loc_parallel(repo_paths: list[Path], start_date: Optional[str] = None,
                         end_date: Optional[str] = None, max_workers: int = 8) -> list[dict]:
    """
    Extract LOC data from multiple repos in parallel.

    Args:
        repo_paths: List of paths to bare git repositories
        start_date: Optional start date filter
        end_date: Optional end date filter
        max_workers: Maximum parallel workers

    Returns:
        List of LOC data dictionaries
    """
    results = []
    total = len(repo_paths)

    print(f"Analyzing {total} repositories in parallel...")

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {
            executor.submit(extract_loc_data, path, start_date, end_date): path
            for path in repo_paths
        }

        completed = 0
        for future in as_completed(futures):
            completed += 1
            path = futures[future]
            loc_data = future.result()
            results.append(loc_data)
            commits = sum(1 for _ in loc_data.values()) if loc_data else 0
            print(f"  [{completed}/{total}] {path.name}: {len(loc_data)} days of activity")

    return results


def aggregate_loc_data(all_data: list) -> dict:
    """
    Aggregate LOC data from multiple repos.

    Args:
        all_data: List of LOC dictionaries from each repo

    Returns:
        Aggregated dictionary mapping dates to total lines added
    """
    aggregated = defaultdict(int)

    for repo_data in all_data:
        for date, lines in repo_data.items():
            aggregated[date] += lines

    return dict(aggregated)


def calculate_color_thresholds(data: dict, num_levels: int = 4) -> list:
    """
    Calculate color thresholds based on the data distribution.

    Args:
        data: Dictionary mapping dates to LOC counts
        num_levels: Number of color levels (excluding zero)

    Returns:
        List of threshold values
    """
    if not data:
        return [1, 10, 50, 100]

    values = sorted([v for v in data.values() if v > 0])

    if not values:
        return [1, 10, 50, 100]

    # Use percentiles for thresholds
    thresholds = []
    for i in range(1, num_levels + 1):
        percentile = i / (num_levels + 1)
        idx = int(len(values) * percentile)
        idx = min(idx, len(values) - 1)
        thresholds.append(max(1, values[idx]))

    # Ensure thresholds are strictly increasing
    for i in range(1, len(thresholds)):
        if thresholds[i] <= thresholds[i - 1]:
            thresholds[i] = thresholds[i - 1] + 1

    return thresholds


def generate_html_chart(data: dict, output_path: Path, thresholds: Optional[list] = None,
                        title: str = "Lines of Code Contribution Chart"):
    """
    Generate a self-contained HTML file with a GitHub-style contribution heatmap.

    Args:
        data: Dictionary mapping dates to LOC counts
        output_path: Path to write the HTML file
        thresholds: Optional custom color thresholds
        title: Chart title
    """
    if thresholds is None:
        thresholds = calculate_color_thresholds(data)

    # GitHub green color palette
    colors = ["#ebedf0", "#9be9a8", "#40c463", "#30a14e", "#216e39"]

    # Calculate date range (last 52 weeks by default, or from data)
    if data:
        all_dates = [datetime.strptime(d, "%Y-%m-%d") for d in data.keys()]
        end_date = max(all_dates)
        # Round to end of week (Saturday)
        end_date += timedelta(days=(5 - end_date.weekday()) % 7)
    else:
        end_date = datetime.now()
        end_date += timedelta(days=(5 - end_date.weekday()) % 7)

    start_date = end_date - timedelta(weeks=52)

    # Build week data
    weeks_data = []
    current_date = start_date

    while current_date <= end_date:
        week = []
        for _ in range(7):
            date_str = current_date.strftime("%Y-%m-%d")
            loc = data.get(date_str, 0)
            week.append({"date": date_str, "loc": loc})
            current_date += timedelta(days=1)
        weeks_data.append(week)

    # Generate HTML
    html = f'''<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{title}</title>
    <style>
        * {{
            box-sizing: border-box;
            margin: 0;
            padding: 0;
        }}

        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
            background-color: #0d1117;
            color: #c9d1d9;
            padding: 40px;
            min-height: 100vh;
        }}

        .container {{
            max-width: 1000px;
            margin: 0 auto;
        }}

        h1 {{
            margin-bottom: 20px;
            font-size: 24px;
            font-weight: 600;
        }}

        .chart-container {{
            background-color: #161b22;
            border: 1px solid #30363d;
            border-radius: 6px;
            padding: 20px;
            overflow-x: auto;
        }}

        .chart {{
            display: flex;
            gap: 3px;
        }}

        .week {{
            display: flex;
            flex-direction: column;
            gap: 3px;
        }}

        .day {{
            width: 11px;
            height: 11px;
            border-radius: 2px;
            cursor: pointer;
            transition: transform 0.1s ease;
        }}

        .day:hover {{
            transform: scale(1.3);
        }}

        .legend {{
            display: flex;
            align-items: center;
            justify-content: flex-end;
            margin-top: 15px;
            gap: 5px;
            font-size: 12px;
            color: #8b949e;
        }}

        .legend-item {{
            width: 11px;
            height: 11px;
            border-radius: 2px;
        }}

        .tooltip {{
            position: fixed;
            background-color: #1f2428;
            border: 1px solid #30363d;
            border-radius: 6px;
            padding: 8px 12px;
            font-size: 12px;
            pointer-events: none;
            opacity: 0;
            transition: opacity 0.15s ease;
            z-index: 1000;
            box-shadow: 0 4px 12px rgba(0, 0, 0, 0.4);
        }}

        .tooltip.visible {{
            opacity: 1;
        }}

        .tooltip-date {{
            font-weight: 600;
            margin-bottom: 2px;
        }}

        .tooltip-loc {{
            color: #58a6ff;
        }}

        .stats {{
            margin-top: 20px;
            display: flex;
            gap: 30px;
            font-size: 14px;
        }}

        .stat-value {{
            font-size: 24px;
            font-weight: 600;
            color: #58a6ff;
        }}

        .stat-label {{
            color: #8b949e;
        }}

        .months {{
            display: flex;
            margin-bottom: 8px;
            margin-left: 0;
            font-size: 11px;
            color: #8b949e;
        }}

        .month-label {{
            position: relative;
        }}
    </style>
</head>
<body>
    <div class="container">
        <h1>{title}</h1>
        <div class="chart-container">
            <div class="months" id="months"></div>
            <div class="chart" id="chart"></div>
            <div class="legend">
                <span>Less</span>
                <div class="legend-item" style="background-color: {colors[0]};"></div>
                <div class="legend-item" style="background-color: {colors[1]};"></div>
                <div class="legend-item" style="background-color: {colors[2]};"></div>
                <div class="legend-item" style="background-color: {colors[3]};"></div>
                <div class="legend-item" style="background-color: {colors[4]};"></div>
                <span>More</span>
            </div>
        </div>
        <div class="stats">
            <div>
                <div class="stat-value" id="total-loc">0</div>
                <div class="stat-label">Total lines added</div>
            </div>
            <div>
                <div class="stat-value" id="active-days">0</div>
                <div class="stat-label">Active days</div>
            </div>
            <div>
                <div class="stat-value" id="max-loc">0</div>
                <div class="stat-label">Best day</div>
            </div>
        </div>
    </div>

    <div class="tooltip" id="tooltip">
        <div class="tooltip-date"></div>
        <div class="tooltip-loc"></div>
    </div>

    <script>
        const data = {json.dumps(data)};
        const thresholds = {json.dumps(thresholds)};
        const colors = {json.dumps(colors)};
        const weeksData = {json.dumps(weeks_data)};

        function getColor(loc) {{
            if (loc === 0) return colors[0];
            if (loc < thresholds[0]) return colors[1];
            if (loc < thresholds[1]) return colors[2];
            if (loc < thresholds[2]) return colors[3];
            return colors[4];
        }}

        function formatDate(dateStr) {{
            const date = new Date(dateStr);
            const options = {{ weekday: 'long', year: 'numeric', month: 'long', day: 'numeric' }};
            return date.toLocaleDateString('en-US', options);
        }}

        function formatNumber(num) {{
            return num.toLocaleString();
        }}

        // Build chart
        const chartEl = document.getElementById('chart');
        const monthsEl = document.getElementById('months');
        const tooltip = document.getElementById('tooltip');

        let currentMonth = null;
        let monthPositions = [];

        weeksData.forEach((week, weekIndex) => {{
            const weekEl = document.createElement('div');
            weekEl.className = 'week';

            week.forEach((day, dayIndex) => {{
                const dayEl = document.createElement('div');
                dayEl.className = 'day';
                dayEl.style.backgroundColor = getColor(day.loc);
                dayEl.dataset.date = day.date;
                dayEl.dataset.loc = day.loc;

                // Track month changes
                const monthName = new Date(day.date).toLocaleDateString('en-US', {{ month: 'short' }});
                if (dayIndex === 0 && monthName !== currentMonth) {{
                    monthPositions.push({{ month: monthName, position: weekIndex * 14 }});
                    currentMonth = monthName;
                }}

                // Tooltip events
                dayEl.addEventListener('mouseenter', (e) => {{
                    tooltip.querySelector('.tooltip-date').textContent = formatDate(day.date);
                    tooltip.querySelector('.tooltip-loc').textContent =
                        day.loc === 0 ? 'No contributions' : `${{formatNumber(day.loc)}} lines added`;
                    tooltip.classList.add('visible');
                }});

                dayEl.addEventListener('mousemove', (e) => {{
                    tooltip.style.left = (e.clientX + 10) + 'px';
                    tooltip.style.top = (e.clientY - 40) + 'px';
                }});

                dayEl.addEventListener('mouseleave', () => {{
                    tooltip.classList.remove('visible');
                }});

                weekEl.appendChild(dayEl);
            }});

            chartEl.appendChild(weekEl);
        }});

        // Add month labels
        monthPositions.forEach(item => {{
            const monthLabel = document.createElement('span');
            monthLabel.className = 'month-label';
            monthLabel.textContent = item.month;
            monthLabel.style.marginLeft = item.position + 'px';
            monthLabel.style.position = 'absolute';
            monthLabel.style.left = (item.position + 20) + 'px';
        }});

        // Simplified month labels
        const monthNames = [];
        let lastMonth = null;
        let weekCount = 0;
        weeksData.forEach((week, i) => {{
            const month = new Date(week[0].date).toLocaleDateString('en-US', {{ month: 'short' }});
            if (month !== lastMonth) {{
                if (lastMonth) monthNames.push({{ name: lastMonth, weeks: weekCount }});
                lastMonth = month;
                weekCount = 1;
            }} else {{
                weekCount++;
            }}
        }});
        if (lastMonth) monthNames.push({{ name: lastMonth, weeks: weekCount }});

        monthNames.forEach(m => {{
            const span = document.createElement('span');
            span.textContent = m.name;
            span.style.width = (m.weeks * 14) + 'px';
            span.style.display = 'inline-block';
            monthsEl.appendChild(span);
        }});

        // Calculate stats
        const totalLoc = Object.values(data).reduce((a, b) => a + b, 0);
        const activeDays = Object.values(data).filter(v => v > 0).length;
        const maxLoc = Math.max(...Object.values(data), 0);

        document.getElementById('total-loc').textContent = formatNumber(totalLoc);
        document.getElementById('active-days').textContent = formatNumber(activeDays);
        document.getElementById('max-loc').textContent = formatNumber(maxLoc);
    </script>
</body>
</html>
'''

    output_path.write_text(html)
    print(f"Generated chart: {output_path}")


def main():
    parser = argparse.ArgumentParser(
        description="Generate a GitHub-style contribution chart based on lines of code added per day.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Authentication (in order of priority):
  1. Environment variables: GITHUB_TOKEN and GITHUB_USER
  2. GitHub CLI (gh): If env vars not set, uses 'gh auth token' and 'gh api user'
     Run 'gh auth login' to authenticate if you have gh installed.

Examples:
  git-byline
  git-byline --start-date 2024-01-01 --end-date 2024-12-31
  git-byline --include-repos repo1,repo2
  git-byline --exclude-repos fork1,fork2
  git-byline --thresholds 10,50,100,500
        """
    )

    parser.add_argument(
        "--user", "-u",
        help="GitHub username (overrides GITHUB_USER env var)"
    )
    parser.add_argument(
        "--output-dir", "-o",
        default=".",
        help="Output directory for generated files (default: current directory)"
    )
    parser.add_argument(
        "--start-date", "-s",
        help="Start date for filtering (YYYY-MM-DD)"
    )
    parser.add_argument(
        "--end-date", "-e",
        help="End date for filtering (YYYY-MM-DD)"
    )
    parser.add_argument(
        "--include-repos", "-i",
        help="Comma-separated list of repo names to include"
    )
    parser.add_argument(
        "--exclude-repos", "-x",
        help="Comma-separated list of repo names to exclude"
    )
    parser.add_argument(
        "--thresholds", "-t",
        help="Comma-separated color thresholds (4 values, e.g., '10,50,100,500')"
    )
    parser.add_argument(
        "--keep-clones", "-k",
        action="store_true",
        help="Keep cloned repositories (default: delete after processing)"
    )
    parser.add_argument(
        "--title",
        default="Lines of Code Contribution Chart",
        help="Chart title"
    )

    args = parser.parse_args()

    # Get configuration
    token, env_user = get_env_config()
    user = args.user or env_user

    if not token:
        print("Error: No GitHub token found.")
        print("  Either set GITHUB_TOKEN environment variable")
        print("  Or run 'gh auth login' to authenticate via GitHub CLI")
        sys.exit(1)

    if not user:
        print("Error: No GitHub username found.")
        print("  Either set GITHUB_USER environment variable, use --user flag,")
        print("  Or run 'gh auth login' to authenticate via GitHub CLI")
        sys.exit(1)

    # Parse arguments
    include_repos = args.include_repos.split(",") if args.include_repos else None
    exclude_repos = args.exclude_repos.split(",") if args.exclude_repos else None

    thresholds = None
    if args.thresholds:
        try:
            thresholds = [int(x.strip()) for x in args.thresholds.split(",")]
            if len(thresholds) != 4:
                print("Error: --thresholds must have exactly 4 comma-separated values")
                sys.exit(1)
        except ValueError:
            print("Error: --thresholds must be numeric values")
            sys.exit(1)

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Fetch repositories
    repos = fetch_repos(token, user, include_repos, exclude_repos)

    if not repos:
        print("No repositories found to process")
        sys.exit(0)

    # Create temporary directory for cloning
    clone_dir = Path(tempfile.mkdtemp(prefix="git-byline-"))
    print(f"Cloning repositories to: {clone_dir}")

    try:
        # Clone all repos in parallel first
        cloned_paths = clone_repos_parallel(repos, token, clone_dir)

        if not cloned_paths:
            print("No repositories were successfully cloned")
            sys.exit(1)

        # Extract LOC data from all repos in parallel
        all_loc_data = extract_loc_parallel(cloned_paths, args.start_date, args.end_date)

        # Aggregate data
        print("\nAggregating data...")
        aggregated_data = aggregate_loc_data(all_loc_data)

        # Sort by date
        sorted_data = dict(sorted(aggregated_data.items(), reverse=True))

        # Write JSON output
        json_path = output_dir / "loc_data.json"
        with open(json_path, "w") as f:
            json.dump(sorted_data, f, indent=2)
        print(f"Generated JSON data: {json_path}")

        # Generate HTML chart
        html_path = output_dir / "chart.html"
        generate_html_chart(sorted_data, html_path, thresholds, args.title)

        # Print summary
        total_loc = sum(sorted_data.values())
        active_days = len([v for v in sorted_data.values() if v > 0])
        print(f"\nSummary:")
        print(f"  Total lines added: {total_loc:,}")
        print(f"  Active days: {active_days}")
        print(f"  Repositories processed: {len(all_loc_data)}")

    finally:
        # Clean up cloned repos
        if not args.keep_clones:
            print(f"\nCleaning up temporary files...")
            shutil.rmtree(clone_dir, ignore_errors=True)
        else:
            print(f"\nCloned repositories kept at: {clone_dir}")


if __name__ == "__main__":
    main()
