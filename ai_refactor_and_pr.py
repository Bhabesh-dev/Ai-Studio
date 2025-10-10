import os, json, subprocess, pathlib, time, re
from typing import List, Dict
import requests
# from openai import OpenAI


MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")  # pick your model
GLOB_PATTERNS = [
    "**/*.cs", "**/*.java",
    "**/*.ts", "**/*.tsx", "**/*.js",
    "**/*.py", "**/*.go", "**/*.rs",
    "**/*.rb", "**/*.php"
]
IGNORE_DIRS = {".git", "bin", "obj", "node_modules", ".venv", "dist", "build", "out"}
BRANCH_PREFIX = "ai-improvements"
PR_TITLE_PREFIX = "AI: code improvements"




def run(cmd:List[str],cwd:str=".")-> str:
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\n{r.stderr}")
    return r.stdout.strip()


def discover_repo_root()-> pathlib.Path:
    return pathlib.Path(run(["git", "rev-parse", "--show-toplevel"]))

def list_files(root: pathlib.Path) -> List[pathlib.Path]:
    files = []
    for pattern in GLOB_PATTERNS:
        for p in root.glob(pattern):
            if not p.is_file():
                continue
            if any(part in IGNORE_DIRS for part in p.parts):
                continue
            files.append(p)
    return files

def load_files_for_model(paths: List[pathlib.Path], root: pathlib.Path) -> List[Dict]:
    out = []
    for p in paths:
        rel = str(p.relative_to(root))
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        out.append({"path": rel, "content": text})
    return out

def parse_origin() -> Dict[str, str]:
    url = run(["git", "config", "--get", "remote.origin.url"])
    # Supports SSH (git@github.com:owner/repo.git) and HTTPS (https://github.com/owner/repo.git)
    if url.startswith("git@github.com:"):
        owner_repo = url.split(":", 1)[1]
    elif "github.com/" in url:
        owner_repo = url.split("github.com/", 1)[1]
    else:
        raise RuntimeError(f"Unsupported origin URL: {url}")
    owner_repo = owner_repo.rstrip(".git").strip("/")
    owner, repo = owner_repo.split("/", 1)
    return {"owner": owner, "repo": repo}


def openai_improve(files_payload: List[Dict]) -> Dict:
    client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])

    schema = {
        "type": "object",
        "properties": {
            "changes": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "language": {"type": "string"},
                        "updated_content": {"type": "string"},
                        "rationale_md": {"type": "string"}
                    },
                    "required": ["path", "updated_content"]
                }
            }
        },
        "required": ["changes"]
    }

    system = (
        "You are a senior software engineer. Improve the provided code files. "
        "Keep public behavior the same unless the change fixes a bug or security issue. "
        "Prefer minimal, surgical changes. Use DI, async/await best practices, logging, "
        "timeouts, and cancellation where appropriate. Never invent unrelated files. "
        "Return STRICT JSON matching the given schema."
    )

    user = (
        "Improve the following files across languages (C#, Java, TS/JS, Python, etc). "
        "For each file, return one object with: path, language, updated_content, rationale_md. "
        "Do not wrap code in backticks. Do not add commentary outside JSON.\n\n"
        f"FILES_JSON:\n{json.dumps(files_payload)}"
    )

    resp = client.responses.create(
        model=MODEL,
        input=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "CodeImprovements",
                "schema": schema,
                "strict": True
            }
        },
        temperature=0.2
    )

    # Prefer the high-level helper if available; fallback to manual extraction.
    data_text = getattr(resp, "output_text", None)
    if not data_text:
        # Robust fallback for SDKs that return a content array
        try:
            data_text = resp.output[0].content[0].text
        except Exception:
            data_text = resp.model_dump_json()  # last resort; user can inspect

    return json.loads(data_text)

def write_changes(root: pathlib.Path, changes: List[Dict]) -> List[str]:
    changed_paths = []
    ai_notes = ["# AI Changes\n"]
    for c in changes:
        path = root / c["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(c["updated_content"], encoding="utf-8")
        changed_paths.append(c["path"])
        rationale = c.get("rationale_md") or ""
        if rationale.strip():
            ai_notes.append(f"\n## {c['path']}\n\n{rationale.strip()}\n")
    if len(ai_notes) > 1:
        (root / "AI_CHANGES.md").write_text("\n".join(ai_notes), encoding="utf-8")
        changed_paths.append("AI_CHANGES.md")
    return changed_paths

def create_branch_and_commit(root: pathlib.Path, files: List[str]) -> str:
    ts = time.strftime("%Y%m%d-%H%M%S")
    branch = f"{BRANCH_PREFIX}/{ts}"
    run(["git", "checkout", "-b", branch], cwd=root)
    run(["git", "add"] + files, cwd=root)
    run(["git", "commit", "-m", f"{PR_TITLE_PREFIX} ({ts})", "-m", "See AI_CHANGES.md for rationale."], cwd=root)
    run(["git", "push", "-u", "origin", branch], cwd=root)
    return branch

def create_github_pr(owner: str, repo: str, head: str, base: str = "main", title: str = "", body: str = "", draft: bool = True) -> str:
    token = os.environ["GITHUB_TOKEN"]
    url = f"https://api.github.com/repos/{owner}/{repo}/pulls"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }
    payload = {"title": title, "head": head, "base": base, "body": body, "draft": draft}
    r = requests.post(url, headers=headers, json=payload, timeout=30)
    if r.status_code not in (200, 201):
        raise RuntimeError(f"GitHub PR create failed: {r.status_code}\n{r.text}")
    return r.json()["html_url"]

def main():
    root = discover_repo_root()
    repo_info = parse_origin()
    files = list_files(root)
    payload = load_files_for_model(files, root)

    print(f"Sending {len(payload)} file(s) to OpenAI…")
    result = openai_improve(payload)
    changes = result.get("changes", [])
    if not changes:
        raise RuntimeError("Model returned no changes.")

    changed_paths = write_changes(root, changes)
    branch = create_branch_and_commit(root, changed_paths)
    title = f"{PR_TITLE_PREFIX} (manual review) - {time.strftime('%Y-%m-%d')}"
    body = (
        "This PR was generated by an automated script using OpenAI Structured Outputs.\n"
        "Auto-merge is disabled (draft PR). Review `AI_CHANGES.md` for rationale.\n"
    )
    pr_url = create_github_pr(repo_info["owner"], repo_info["repo"], head=branch, base="main", title=title, body=body, draft=True)
    print("Opened draft PR:", pr_url)

if __name__ == "__main__":
    if "OPENAI_API_KEY" not in os.environ:
        raise SystemExit("Missing OPENAI_API_KEY")
    if "GITHUB_TOKEN" not in os.environ:
        raise SystemExit("Missing GITHUB_TOKEN")
    main()