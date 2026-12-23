"""Read-only check of the configured Git transport (not the API CLI)."""
from forge.config import env
from forge.gitcode.transport import git_protocol, git_remote, run_git

def main():
    project = env("PROJECT")
    branch = env("BASE_BRANCH", "main")
    print("Git transport:", git_protocol())
    print("Project:", project)
    print("Branch:", branch)
    ref = run_git(".", "ls-remote", "--exit-code", "--heads", git_remote(project),
                  "refs/heads/" + branch, auth=True)
    print(ref.decode().strip())
    print("GIT TRANSPORT TEST PASSED")


if __name__ == "__main__":
    main()
