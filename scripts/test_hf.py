"""One-off check: can this laptop write to the private Hugging Face dataset?"""
from pathlib import Path

try:
    import tomllib  # Python 3.11+
except ImportError:
    raise SystemExit("Python 3.11 or newer is needed. Tell me your Python version.")

from huggingface_hub import HfApi, hf_hub_download

ROOT = Path(__file__).resolve().parents[1]
cfg = tomllib.loads((ROOT / ".streamlit" / "secrets.toml").read_text(encoding="utf-8"))
token, repo = cfg["BZW_HF_TOKEN"], cfg["BZW_HF_REPO"]

api = HfApi(token=token)
print("Logged in as:", api.whoami()["name"])

info = api.dataset_info(repo)
print("Dataset:", info.id, "| private:", info.private)

tmp = ROOT / "_hf_test.txt"
tmp.write_text("hello from breeze-workspace", encoding="utf-8")

api.upload_file(
    path_or_fileobj=str(tmp),
    path_in_repo="_test/hello.txt",
    repo_id=repo,
    repo_type="dataset",
    commit_message="connection test",
)
print("Upload OK")

local = hf_hub_download(repo_id=repo, filename="_test/hello.txt",
                        repo_type="dataset", token=token)
print("Download OK:", Path(local).read_text(encoding="utf-8"))

api.delete_file("_test/hello.txt", repo_id=repo, repo_type="dataset",
                commit_message="remove connection test")
tmp.unlink()
print("Cleanup OK. Hugging Face connection works.")