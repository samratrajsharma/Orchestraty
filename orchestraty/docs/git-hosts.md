# Git hosts

Team sync uses the repository's own git remote. Nothing else is needed on the host: each device writes its record to `refs/orchestraty/<handle>/<device>`, and teammates fetch those refs with the branches they name.

The host decides two things:

- **Whether it keeps custom refs.** If it refuses `refs/orchestraty/...`, or accepts it but hides it from readers, the record goes to the ordinary branch `orchestraty/records` instead. After each custom-ref push, Orchestraty fetches the ref back through the remote's fetch URL to check that readers can see it. The next changed record tries the custom ref again, and readers read both places. A gateway that answers HTTP 403 to a push of anything but a branch, such as the git proxy of an agent's cloud container, counts as a refusal too.
- **Whether writers can push `orchestraty/records`.** If the host refuses that branch too, `orch team log` and `orch doctor` name the branch and say how to allow it.

A failed connection is not a refusal: the record stays where it was and goes again after 30 seconds, then after a minute, two, and so on, at most once an hour.

Credentials in the remote URL (`https://user:token@host/...`) are used by git as you configured them. Orchestraty never shows them, or the URL's query string, in `orch status`, `orch doctor`, `orch team log`, its logs or its own files.

These notes come from each host's documentation, checked on 2 December 2026. Team sync has been tested against local bare repositories and against GitHub. The runs on the other hosts below have not been done yet; [Checking a host](#checking-a-host) gives the steps.

## Per host

### GitHub

- Custom refs: accepted and fetchable (tested).
- `[skip ci]` in a commit message skips GitHub Actions push workflows. The README shows how to leave `orchestraty/records` out of a branch-push workflow.

### GitLab.com

- URLs: `https://gitlab.com/group/subgroup/repo.git` and `git@gitlab.com:group/subgroup/repo.git` (keep every subgroup). `altssh.gitlab.com` on port 443 also works for ssh. ([nested project URLs](https://docs.gitlab.com/user/compliance/compliance_frameworks/), [alternative SSH port](https://docs.gitlab.com/user/gitlab_com/#alternative-ssh-port))
- Custom refs: not documented for `refs/orchestraty/*`; to check in a real run. GitLab reserves `refs/environments/`, `refs/keep-around/`, `refs/merge-requests/` and `refs/pipelines/`. ([Gitaly hidden refs](https://docs.gitlab.com/administration/gitaly/troubleshooting/#repository-pushes-fail-with-a-deny-updating-a-hidden-ref-error))
- `[skip ci]`: skips the push pipeline; execution policies can override it. ([skip a pipeline](https://docs.gitlab.com/ci/pipelines/#skip-a-pipeline))
- `orchestraty/records`: if a protection rule covers it, add the writers to **Allowed to push and merge**, and turn on **Allow force push** for compaction. ([protected branches](https://docs.gitlab.com/user/project/repository/branches/protected/))

### Bitbucket Cloud

- URLs: `https://bitbucket.org/workspace/repo.git` (often shown with `username@` before the host) and `git@bitbucket.org:workspace/repo.git`. ([remote URLs](https://support.atlassian.com/bitbucket-cloud/docs/change-the-remote-url-to-your-repository/))
- Custom refs: not documented; to check in a real run.
- `[skip ci]`: skips Bitbucket Pipelines for the pushed commit. ([pipeline start conditions](https://support.atlassian.com/bitbucket-cloud/docs/pipeline-start-conditions/))
- `orchestraty/records`: give the writers **Write access** on the branch, and check repository and project restrictions that match it, including ones that block history rewrites. A refusal reads like `Permission denied to update branch ...`. ([branch permissions](https://support.atlassian.com/bitbucket-cloud/docs/use-branch-permissions/))

### Azure DevOps Services

- URLs: `https://dev.azure.com/org/project/_git/repo` (often shown with `org@` before the host), the older `https://org.visualstudio.com/project/_git/repo`, and `git@ssh.dev.azure.com:v3/org/project/repo`. ([SSH clone](https://learn.microsoft.com/en-us/azure/devops/repos/git/use-ssh-keys-to-authenticate?view=azure-devops#step-3-clone-the-git-repository-by-using-ssh))
- Custom refs: not documented; to check in a real run. Azure can filter what a fetch sees on some repositories ("limited refs"), which Orchestraty's read-back check catches. ([limited refs](https://learn.microsoft.com/en-us/previous-versions/azure/devops/all/git/limited-refs?view=azure-devops-2020#bypassing-limited-refs))
- `[skip ci]`: skips push CI; required pull-request builds and tag triggers still run. ([skipping CI](https://learn.microsoft.com/en-us/azure/devops/pipelines/repos/azure-repos-git?view=azure-devops#skipping-ci-for-individual-pushes))
- `orchestraty/records`: give the writers **Contribute** on the branch. If a required policy covers it, leave the branch out of the policy or give its writers **Bypass policies when pushing**. **Force push** is needed for compaction. A refusal reads like `TF402455: Pushes to this branch are not permitted`. ([branch security](https://learn.microsoft.com/en-us/azure/devops/repos/git/branch-permissions?view=azure-devops))

### Gitea and Forgejo

- URLs: use the clone URLs your instance shows; typically `https://host/owner/repo.git` and `git@host:owner/repo.git`.
- Custom refs: git accepts them unless the server's git config hides them (`receive.hideRefs`, `uploadpack.hideRefs`); to check in a real run.
- `[skip ci]`: skips Gitea Actions and Forgejo Actions by default; an administrator can change the skip strings. ([Gitea](https://docs.gitea.com/administration/config-cheat-sheet/#actions-actions), [Forgejo](https://forgejo.org/docs/latest/admin/config-cheat-sheet/#actions-actions))
- `orchestraty/records`: allow the writers' pushes in any matching protection rule, and force pushes for compaction. ([Gitea protected branches](https://docs.gitea.com/1.27/usage/access-control/protected-branches/), [Forgejo permissions](https://forgejo.org/docs/latest/user/collaboration/repo-permissions/))

## Checking a host

`scripts/two_machines.py --remote` plays two teammates on one computer against a real repository: discovery, a note in each agent, an outage and a squash merge. It needs a new, empty, private repository that you own; it refuses one that already holds anything.

1. Create the repository with no README or other first commit:
   - **GitLab.com:** a blank project, visibility **Private**, **Initialize repository with a README** unchecked.
   - **Bitbucket Cloud:** **Create → Repository**, **Private**, **Include a README?** set to **No**.
   - **Azure DevOps:** in a private project, **Repos → Files → New repository**, type Git, no README or ignore file.
   - **Gitea or Forgejo:** **New Repository**, **Private**, initialization unchecked.
2. From a clone of Orchestraty, in PowerShell, with the repository's HTTPS clone URL (without a user name, token or query):

   ```powershell
   $RepoUrl = 'https://gitlab.com/group/orchestraty-host-check.git'
   git ls-remote --refs -- $RepoUrl
   python -B scripts/two_machines.py --remote $RepoUrl --keep
   ```

   The `git ls-remote` line signs you in once through your credential manager and should list nothing.
3. **A pass** ends with `The two-machine run passed`. The discovery line says whether the record went to the custom ref or to `orchestraty/records`.
4. **A failure:** send the host, the exit code, the last step that passed and the first error line. With `--keep`, the folder printed as `Kept:` holds `alice/state/logs/coordinator.log` and `bob/state/logs/coordinator.log`. Remove secrets and private names before sending anything.
5. Delete the repository afterwards:
   - **GitLab.com:** project **Settings → General → Advanced → Delete project** (GitLab.com deletes it after a delay).
   - **Bitbucket Cloud:** **Repository settings → Delete repository**.
   - **Azure DevOps:** **Project settings → Repositories**, the repository's menu, **Delete**.
   - **Gitea or Forgejo:** **Settings → Danger Zone → Delete This Repository**.
