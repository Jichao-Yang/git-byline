# git-byline

A tool that generates a GitHub-style contribution chart, but instead of counting commits, it counts lines of code added per day across all of a user's GitHub repos.

## Features

- Fetches all repositories owned by a GitHub user (including private repos)
- Uses optimized cloning (`--bare --filter=blob:none`) for speed
- Extracts daily lines of code added from git history
- Generates a self-contained HTML visualization with GitHub-style green heatmap
- Outputs raw data as JSON for further analysis
- Tooltips showing date and LOC count on hover
- Auto-calculated or configurable color thresholds
- Date range filtering
- Repository include/exclude filters

## Installation

```bash
# Clone the repository
git clone https://github.com/Jichao-Yang/git-byline.git
cd git-byline

# Install dependencies
pip install -r requirements.txt

# Or install as a package
pip install -e .
```

## Configuration

### Option 1: GitHub CLI (Recommended)

If you have [GitHub CLI](https://cli.github.com/) installed, just authenticate:

```bash
gh auth login
```

The tool will automatically use your gh credentials.

### Option 2: Environment Variables

```bash
export GITHUB_TOKEN="your_github_personal_access_token"
export GITHUB_USER="your_github_username"
```

The token needs the `repo` scope to access private repositories.

## Usage

### Basic Usage

```bash
python git_byline.py
```

This will:
1. Fetch all repos owned by the user
2. Clone each repo temporarily
3. Extract LOC data
4. Generate `loc_data.json` and `chart.html` in the current directory

### Command Line Options

```
usage: git_byline.py [-h] [--user USER] [--output-dir OUTPUT_DIR]
                     [--start-date START_DATE] [--end-date END_DATE]
                     [--include-repos INCLUDE_REPOS] [--exclude-repos EXCLUDE_REPOS]
                     [--thresholds THRESHOLDS] [--keep-clones] [--title TITLE]

options:
  -h, --help            show this help message and exit
  --user, -u USER       GitHub username (overrides GITHUB_USER env var)
  --output-dir, -o DIR  Output directory for generated files (default: current)
  --start-date, -s DATE Start date for filtering (YYYY-MM-DD)
  --end-date, -e DATE   End date for filtering (YYYY-MM-DD)
  --include-repos, -i   Comma-separated list of repo names to include
  --exclude-repos, -x   Comma-separated list of repo names to exclude
  --thresholds, -t      Comma-separated color thresholds (4 values)
  --keep-clones, -k     Keep cloned repositories after processing
  --title TITLE         Chart title
```

### Examples

```bash
# Generate chart for a specific date range
python git_byline.py --start-date 2024-01-01 --end-date 2024-12-31

# Only include specific repos
python git_byline.py --include-repos myproject,awesome-tool

# Exclude forks or certain repos
python git_byline.py --exclude-repos fork1,old-project

# Custom color thresholds
python git_byline.py --thresholds 10,50,100,500

# Save to a specific directory
python git_byline.py --output-dir ./reports
```

## Output

The tool generates two files:

### `loc_data.json`

```json
{
  "2025-01-10": 420,
  "2025-01-08": 150,
  "2025-01-05": 89
}
```

### `chart.html`

A self-contained HTML file with:
- GitHub-style green contribution heatmap
- Interactive tooltips showing date and LOC count
- Summary statistics (total LOC, active days, best day)
- Dark theme matching GitHub's appearance

## How It Works

1. **Fetch Repos**: Uses GitHub API (`GET /user/repos?affiliation=owner`) to get all repositories owned by the user
2. **Clone**: Clones each repo using `--bare --filter=blob:none` for minimal data transfer
3. **Extract**: Runs `git log --all --format=">>>%ad" --date=short --numstat` to get daily lines added
4. **Aggregate**: Combines data from all repos into a single dataset
5. **Visualize**: Generates an HTML heatmap with the contribution data

## Notes

- Binary files are automatically skipped (they show as `-` in numstat)
- Private repos require a token with `repo` scope
- The token is used in clone URLs but never stored or logged
- Temporary clones are deleted after processing (unless `--keep-clones` is used)

## License

MIT License - see [LICENSE](LICENSE) for details.
