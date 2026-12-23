"""Read-only check of the configured Git transport (not the API CLI)."""
from core import env, git_protocol, git_remote, run_git

project = env("PROJECT")
branch = env("BASE_BRANCH", "main")
print("Git transport:", git_protocol())
print("Project:", project)
print("Branch:", branch)
ref = run_git(".", "ls-remote", "--exit-code", "--heads", git_remote(project),
              "refs/heads/" + branch, auth=True)
print(ref.decode().strip())
print("GIT TRANSPORT TEST PASSED")
