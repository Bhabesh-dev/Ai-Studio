import os
import json
import subprocess
from github import Github
from transformers import AutoTokenizer, AutoModelForCausalLM, pipeline

# --- Config ---
MODEL_NAME = "codellama/CodeLlama-7b-Instruct-hf"
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
REPO_NAME = "your-org/your-repo"
PR_NUMBER = int(os.getenv("PR_NUMBER"))

# --- Setup Model ---
tokenizer = AutoTokenizer.from_pretrained(MODEL_NAME)
model = AutoModelForCausalLM.from_pretrained(MODEL_NAME, device_map="auto")
llm_pipeline = pipeline("text-generation", model=model, tokenizer=tokenizer, max_new_tokens=1024)

# --- Fetch PR Diff ---
gh = Github(GITHUB_TOKEN)
repo = gh.get_repo(REPO_NAME)
pr = repo.get_pull(PR_NUMBER)
diff = pr.patch_url  # Or fetch using pr.get_files()

# Alternative: Get unified diff text
files_changed = pr.get_files()
code_chunks = []
for f in files_changed:
    code_chunks.append((f.filename, f.patch))

# --- Prompt Template ---
PROMPT_TEMPLATE = """
You are a senior software engineer and security expert.
Review the following code changes for:
1. Security vulnerabilities
2. Coding best practices
3. Merge readiness

Follow this EXACT JSON format:
{
  "security_issues": [{"file": "filename", "line": line_number, "severity": "HIGH|MEDIUM|LOW", "issue": "description", "suggestion": "how to fix"}],
  "best_practice_issues": [{"file": "filename", "line": line_number, "issue": "description", "suggestion": "how to fix"}],
  "merge_recommendation": "APPROVE|REQUEST_CHANGES",
  "general_comment": "Encouraging note to developer"
}

Code to review:
File: {filename}
Changes:
{code}
"""

# --- Review Each File ---
all_reviews = []
for filename, patch in code_chunks:
    prompt = PROMPT_TEMPLATE.format(filename=filename, code=patch)
    output = llm_pipeline(prompt)[0]['generated_text']
    
    # Extract JSON
    try:
        json_start = output.find("{")
        json_end = output.rfind("}") + 1
        review_data = json.loads(output[json_start:json_end])
        all_reviews.append(review_data)
    except Exception as e:
        print(f"Error parsing JSON: {e}")

# --- Post Comments Back to PR ---
for review in all_reviews:
    for issue in review["security_issues"] + review["best_practice_issues"]:
        pr.create_review_comment(
            body=f"[{issue['severity'] if 'severity' in issue else 'INFO'}] {issue['issue']}\nSuggestion: {issue['suggestion']}",
            commit_id=pr.head.sha,
            path=issue["file"],
            line=issue["line"]
        )

# Final comment
merge_rec = "APPROVE" if all(r["merge_recommendation"] == "APPROVE" for r in all_reviews) else "REQUEST_CHANGES"
pr.create_issue_comment(f"**Merge Recommendation:** {merge_rec}\n\nGeneral Notes:\n" + "\n".join(r["general_comment"] for r in all_reviews))
