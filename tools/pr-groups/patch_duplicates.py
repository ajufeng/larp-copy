#!/usr/bin/env python3
"""Find likely duplicate pull-request diffs without changing repository state."""

import argparse
import json
import subprocess
import sys
from collections import defaultdict

DEFAULT_REPO = "larpcity/larp"


def git_supports_verbatim():
    """Return True/False for support, or None when the Git executable is missing."""
    try:
        result = subprocess.run(
            ["git", "patch-id", "--verbatim"],
            input="",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except FileNotFoundError:
        return None
    except OSError as error:
        raise RuntimeError(f"could not run git: {error}") from error
    return result.returncode == 0


def verbatim_patch_id(patch):
    """Return Git's verbatim patch-id, or None for an empty/unhashable diff.

    Pass diff bytes unchanged: text mode would normalize CRLF and bare CR
    while reading, then translate LF on Windows while writing to Git.
    """
    if isinstance(patch, str):
        patch = patch.encode("utf-8")
    if not patch.strip():
        return None
    try:
        result = subprocess.run(
            ["git", "patch-id", "--verbatim"],
            input=patch,
            capture_output=True,
            check=False,
        )
    except FileNotFoundError:
        raise RuntimeError("git executable not found") from None
    except OSError as error:
        raise RuntimeError(f"could not run git: {error}") from error
    if result.returncode:
        detail = (
            result.stderr.decode("utf-8", "replace").strip()
            or f"exit code {result.returncode}"
        )
        raise RuntimeError(f"git patch-id failed: {detail}")
    fields = result.stdout.split()
    return fields[0].decode("ascii") if fields else None


def compare_diffs(diffs):
    """Compare {PR number: patch bytes or text}; return records and matching groups."""
    records = []
    by_id = defaultdict(list)
    for number in sorted(diffs):
        identifier = verbatim_patch_id(diffs[number])
        records.append({"number": number, "patch_id": identifier})
        if identifier is not None:
            by_id[identifier].append(number)
    duplicates = sorted(
        (sorted(numbers) for numbers in by_id.values() if len(numbers) > 1),
        key=lambda group: group[0],
    )
    return {"pull_requests": records, "matches": duplicates}


def fetch_diff(repo, number):
    """Return the PR diff bytes from gh without changing line endings."""
    try:
        result = subprocess.run(
            ["gh", "pr", "diff", str(number), "--repo", repo],
            capture_output=True,
            check=False,
        )
    except FileNotFoundError:
        raise RuntimeError("GitHub CLI executable 'gh' not found") from None
    except OSError as error:
        raise RuntimeError(f"could not run gh for PR #{number}: {error}") from error
    if result.returncode:
        detail = (
            result.stderr.decode("utf-8", "replace").strip()
            or f"exit code {result.returncode}"
        )
        raise RuntimeError(f"gh pr diff #{number} failed: {detail}")
    return result.stdout


def render_report(result):
    records = result["pull_requests"]
    lines = [f"Compared {len(records)} pull-request diffs using `git patch-id --verbatim`.", ""]
    duplicates = {number for group in result["matches"] for number in group}
    for record in records:
        number = record["number"]
        identifier = record["patch_id"]
        if identifier is None:
            status = "no patch-id (empty or binary-only diff)"
        elif number in duplicates:
            status = f"matching patch ID `{identifier}`"
        else:
            status = f"no matching patch ID `{identifier}`"
        lines.append(f"- #{number}: {status}")
    lines.append("")
    if result["matches"]:
        lines.append("Matching patch-ID candidates (inspect the diffs before deciding):")
        lines.extend(f"- " + ", ".join(f"#{number}" for number in group) for group in result["matches"])
    else:
        lines.append("No matching patch IDs found; this does not prove the diffs are unrelated.")
    lines.append("")
    lines.append("A matching patch ID is only a candidate: patch IDs do not prove semantic equivalence.")
    lines.append("The comparison hashes each complete textual PR diff; it does not detect partial overlap or compare binary payloads. Inspect the complete diffs before deciding.")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Find possible duplicate open PR diffs by verbatim Git patch-id.")
    parser.add_argument("--pr", type=int, nargs="+", required=True, help="at least two open PR numbers to compare")
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub repository (owner/name)")
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    args = parser.parse_args(argv)
    if len(args.pr) < 2:
        parser.error("--pr needs at least two PR numbers")
    if len(set(args.pr)) != len(args.pr):
        parser.error("--pr numbers must be unique")
    try:
        supports_verbatim = git_supports_verbatim()
        if supports_verbatim is None:
            raise RuntimeError("git executable not found; install Git 2.39 or newer.")
        if not supports_verbatim:
            print("Git 2.39 or newer is required for `git patch-id --verbatim`.", file=sys.stderr)
            return 1
        diffs = {number: fetch_diff(args.repo, number) for number in args.pr}
        result = compare_diffs(diffs)
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2) if args.json else render_report(result))
    return 3 if result["matches"] else 0


if __name__ == "__main__":
    sys.exit(main())