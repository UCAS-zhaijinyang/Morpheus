"""Validated employee profiles and daily schedules for the enterprise runtime."""

import argparse
import json

import json5


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def read_profiles(directory, limit):
    paths = sorted(directory.glob("*.jsonc"))
    if not paths:
        raise ValueError(f"no employee profiles in {directory}")
    if limit and len(paths) < limit:
        raise ValueError(f"requested {limit} employees, found {len(paths)}")
    profiles = []
    for path in paths[:limit]:
        with path.open(encoding="utf-8") as handle:
            profile = json5.load(handle)
        if not isinstance(profile, dict) or profile.get("id") != path.stem:
            raise ValueError(f"profile id must match its filename: {path}")
        profiles.append(profile)
    return profiles


def read_schedule(path, day):
    """Read ordered activities for the requested day."""
    with path.open(encoding="utf-8") as handle:
        data = json.load(handle)
    if isinstance(data, dict):
        data = data.get(day)
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected a list of activities for {day}")
    for index, row in enumerate(data):
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("Activity"), str)
            or not row["Activity"].strip()
        ):
            raise ValueError(f"{path}: invalid Activity at index {index}")
        if not isinstance(row.get("Time"), str) or not row["Time"].strip():
            raise ValueError(f"{path}: invalid Time at index {index}")
    return data
