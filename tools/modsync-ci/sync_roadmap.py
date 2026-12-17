"""Reconcile the generated section of the ModSync roadmap from GitHub."""
import argparse
import json
import os
import re
from urllib.request import Request, urlopen

START = "<!-- roadmap:live:start -->"
END = "<!-- roadmap:live:end -->"
REQUEST = "roadmap-request"
AGENT_ACTIVE = "agent-in-progress"


def api(path, payload=None):
    url = "https://api.github.com/repos/" + os.environ["GITHUB_REPOSITORY"] + path
    headers = {
        "Authorization": "Bearer " + os.environ["GH_TOKEN"],
        "Accept": "application/vnd.github+json",
    }
    if payload is not None:
        headers["Content-Type"] = "application/json"
    data = None if payload is None else json.dumps(payload).encode()
    with urlopen(Request(url, data, headers, method="PATCH" if data else "GET"), timeout=30) as response:
        return json.load(response)


def title(item):
    # GitHub titles are user input. Avoid links, HTML, and notification mentions.
    text = " ".join(item["title"].split()).replace("@", "＠")
    return re.sub(r"([\\`*_{}\[\]<>!|])", r"\\\1", text)


def section(items):
    groups = {
        "Planning requests": [],
        "Open issues": [],
        "In progress": [],
        "In review": [],
    }
    for item in sorted(items, key=lambda item: item["number"]):
        labels = {label["name"] for label in item["labels"]}
        if "pull_request" in item:
            group = "In progress" if item.get("draft") else "In review"
        elif AGENT_ACTIVE in labels:
            group = "In progress"
        elif REQUEST in labels:
            group = "Planning requests"
        else:
            group = "Open issues"
        owners = [assignee["login"] for assignee in item["assignees"]
                  if re.fullmatch(r"[A-Za-z0-9_-]+", assignee["login"])]
        owner_text = " (" + ", ".join(owners) + ")" if owners else ""
        groups[group].append(f'- #{item["number"]} {title(item)}{owner_text}')
    lines = ["## Current work on GitHub",
             "This section updates from the tracker. Draft PRs and explicitly marked agent work are in progress.", ""]
    for group, entries in groups.items():
        lines.extend([f"### {group}", "", *(entries or ["None."]), ""])
    return START + "\n" + "\n".join(lines) + END


def update_body(body, generated):
    if START not in body and END not in body:
        return body.rstrip() + "\n\n" + generated + "\n"
    if body.count(START) != 1 or body.count(END) != 1 or body.index(END) < body.index(START):
        raise ValueError("Roadmap markers are malformed")
    return body[:body.index(START)] + generated + body[body.index(END) + len(END):]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("number", type=int)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    items = []
    page = 1
    while True:
        batch = api(f"/issues?state=open&per_page=100&page={page}")
        items.extend(item for item in batch if item["number"] != args.number)
        if len(batch) < 100:
            break
        page += 1
    path = f"/issues/{args.number}"
    issue = api(path)
    if "pull_request" in issue or issue["title"] != "ModSync development roadmap":
        raise ValueError("Configured roadmap issue has the wrong identity")
    body = issue["body"] or ""
    new_body = update_body(body, section(items))
    if args.dry_run:
        print(new_body)
    elif new_body != body:
        api(path, {"body": new_body})
        print(f"Synchronized {len(items)} open items to issue #{args.number}")
    else:
        print("Roadmap already current")


if __name__ == "__main__":
    main()
