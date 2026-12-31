# Changelog

Notable changes to Orchestraty. The first release is 0.1.0, on PyPI as `orchestraty`.

## 0.4.0 (31 December 2026)

Know what the agents did: why a note came, which branch to review first, the order to merge in, who made a line, and what happened while you were away, each answered from the record and git. None of it makes a network call or runs a model, and the same record and git give the same answer.

After upgrading from 0.3.x there is nothing to run: the background process restarts by itself with the new version, and the hook script is as it was. The record moves to a new schema the first time it starts, so an earlier version can't read it afterwards (see Changed). From a version before 0.3.0, run `orch init --agent all` once.

### Added

- `orch why`: the evidence behind a finding, from what the record holds: its rule and why it has its strength, the change, the sessions, where they meet, what happened since, what would settle it, and how to label it. With no finding, the newest open findings of the repository you are in.
- `orch review`: a repository's open branches (the sessions' own, cloud agents' and teammates'), the one to review first at the top, each with the facts behind its place: its breaking changes and how many places call them, the changed functions no test calls, the findings it shares with other branches, its size, and the branches built on it.
- `orch merge-plan`: the order to merge the open branches in, by steps, with the check to run after each and the branches to update before they merge. A branch built on another comes after it, one that changes what another uses comes before it, and two that each need the other are one step. It advises; it never merges.
- `orch brief`: a branch's summary for its pull request, in Markdown under 40 lines: its place in the merge plan, the sessions that made its commits, what it changes, its overlaps with the other open branches and how each was settled, and what is still open. It prints; it posts nothing.
- `orch blame`: lines, or a function's contract changes, back to the session, agent and branch that made them, also after a rebase, a cherry-pick or a squash merge.
- `orch trail`: what each session of a repository did in the last 24 hours, or since a time you give; `orch trail --session` tells one session's story in time order.
- `orch digest`: one summary of a day in every watched repository: the sessions, their commits, the branches merged, the overlaps found, the notes delivered and acted on, the risks still open, and the merge plan. With `orch config digest on`, the background process writes the day before's to `digests/` in the state folder each day, and keeps the last 30.
- Stacked work: a session that builds on another's unmerged branch hears when that branch moves on and changes the contract of a function it uses or changes (S1, medium), and the branch it builds on shows that it has a child (S2, weak). It is on by default; `orch config stacks off` stops it.
- `orch events` logs when each session's branch was first ready (pushed, its session ended, or first seen) and when its work reached the default branch, and how: a merge commit, a fast-forward, a squash or a rebase (`branch_ready` and `branch_merged`).
- `orch stats` says, week by week, how many branches merged and how many of them in the order `orch review` or `orch merge-plan` last showed, the median and 90th percentile time from ready to merged, the labels given and how many said false, and how often `orch why` and `orch trail` answered. The orders shown and those answers' times stay in `know.json` in the state folder, and `--summary` keeps the counts only.
- Three MCP tools give an agent what these commands give you: `why`, the evidence behind a note it got; `provenance`, who changed a line or a function lately and what it caused; and `branch_brief`, the brief of its own branch. Names in them are cleaned as notes clean them, and they carry no task line, note text or label reason.
- The dashboard shows why a finding holds and each session's trail, and has Review, Merge plan and Digest views, in the commands' own words.
- `share.commits: pushed` in a team policy adds the ids of each session's commits the remote has to each teammate's record, so `orch blame` and `orch brief` name the teammate's session behind a commit, also once their branch is merged or deleted. It is `none` by default, and each teammate agrees again before it widens what they share.
- A guide, `orchestraty/docs/know.md`: each of these commands, the question it answers, and an example.

### Changed

- The record becomes schema 8 when the coordinator opens it. Schema 7 adds the commits each session made, by id and patch id, and schema 8 the commit ids teammates' records name; every row an earlier record holds stays as it was. After that, 0.3.x refuses the record with its "newer Orchestraty" message; to go back, move the record aside, with its `-wal` and `-shm` files.

### Fixed

- A new record appears only once its tables are in. Making it created the file first and the tables after, so `orch status` or `orch ui` reading at that moment could stop with "no such table: repos". It is now made whole beside its place and moved there.

## 0.3.2 (22 December 2026)

Fixes found by the weekly test run and in use.

After upgrading from 0.3.0 or 0.3.1 there is nothing to run: the background process restarts by itself with the new version, and the hook script and the record are as they were. From an earlier version, run `orch init --agent all` once.

### Fixed

- On Windows, after a push your team record (which of your branches have agent sessions on them) could stay unsent until your next push. Team sync's threads wrote the file it keeps its state in at the same time, and Windows refuses to replace a file another handle has open. Writes now take turns and wait such a moment out, a read that fails is no longer taken for an empty file, and a record push that an error stopped goes again 30 seconds later instead of at your next push.
- Two sessions holding the very same copy of a file (after a worktree's commit was fast-forwarded into the main checkout, say) were told to agree on one version of a function both had changed. They have one already, so no note asks it now.

## 0.3.1 (20 December 2026)

Fixes from the first end-to-end test of 0.3.0, on Linux and against a real GitHub repository.

After upgrading from 0.3.0 there is nothing to run: the background process restarts by itself with the new version, and the hook script and the record are as they were. From an earlier version, run `orch init --agent all` once.

### Fixed

- On Linux and macOS, a named pipe (or a device) in a project stopped the background process for every project: it waited for ever to read it. Orchestraty now reads regular files only, and never waits for one; pipes, sockets and devices in a folder project are left out, and a tracked file that became one is listed as not compared.
- A TypeScript file that could not be read (saved in an encoding other than UTF-8, say) had every export reported as removed, in the fallback that reads exports from source. It is listed as not compared instead, as is a file over 2,000,000 bytes, which is no longer read whole.
- A teammate's record that one team fetch left out, past its limits (64 writers, four devices a person, 4 MiB), was then dropped as a rollback for good, until that teammate pushed again. It is admitted again as soon as a fetch has room for it; an older record put in its place is still dropped.
- A teammate whose record is no longer on the remote (after `orch team off --forget`, say) stayed listed in `orch status` and the dashboard as if it were there, and so did the teammates of a remote synced before. They are left out; the last sequence read still holds if the record comes back.
- A team fetch brought every branch whose name starts with a name in a teammate's record (a record that names `f` fetched `feat/...` and `fix/...` too), and what was no longer needed stayed in Orchestraty's own repository for good. It fetches the named branches and no others (of more than 100, those the newest records name), and prunes its repository, at most once a day, once it has grown by 20 MiB.
- On Windows and macOS, teammates' branches whose folders differ only in case (`Feature/login` and `feature/signup`) were mixed up, so one of them counted as deleted. On every system, a branch `feat` could not be fetched after `feat/x`.
- The limits of one team read (64 writers, four devices a person, 4 MiB) were filled in alphabetical order and before any check: old devices, junk or records of people nobody listed kept real teammates out, those last in the alphabet first. Everyone's newest device is now read before anyone's second, people in the people file before others; and a record the policy refuses takes no place. `orch status` says which limit left a record out, and calls a record on `orchestraty/records` by its file there; `orch status --json` gives each teammate's record its `store`.
- Where a host or a git gateway answers HTTP 403 to a push of anything but a branch (the git proxy of an agent's cloud container does), team records were never sent. They go to `orchestraty/records` there, as on any host that refuses custom refs. `orch team off --forget` prints the command for a record ref it may not delete, and a failed record push no longer gives git's remark about negotiation as the reason.
- Behind a proxy that signs in for you, `orch team on` took a private repository for a public one and refused. What comes back through a proxy is checked again without it; when that cannot tell, `orch team on` and `orch doctor` say so and sync can go on.
- A record someone else wrote in this device's file on `orchestraty/records` was written over, and teammates who had read it then dropped this device's own records, for good when its sequence number was high. This device now sends nothing more and says so, as it already did for its record ref: `orch team device --new` gives it a new identity.
- A record push that arrived but whose answer was lost (a dropped connection) could make the next one end in "another machine writes as this device", with nothing sent after it.
- A device that turned team sync off with `--forget` and on again, or whose copy of the records was lost, numbered its records from 1 again, and teammates dropped them as old. The numbers go on from the last one.
- `orch team push` by hand did not show in `orch status` or among the sent records of `orch team log`.
- On Linux and macOS, other users of the computer could read Orchestraty's state folder, and in it the copies of the files of a project without git, secrets among them. The folder is open to you only now (an existing one once the background process starts again). Of such a project only code, Markdown and settings files are copied, never a file that usually holds secrets (`.env`, `*.pem`, `credentials.json` and so on), and what earlier versions copied of the others is deleted.
- A filter program named by a repository's own git config, or by a submodule's, ran whenever Orchestraty compared the working copy, as it does when you run `git diff` yourself, and so did the repository's `post-index-change` hook. Orchestraty's own git commands no longer start either. Filters of your own git config, such as Git LFS's, still run; when one fails (it was uninstalled, say), changes are compared without it instead of not at all. A submodule counts as changed once it is at another commit: what changes inside it belongs to its own repository.
- A background process stuck in one step still counted as running, so nothing said why notes stopped. Once one pass takes more than a minute, `orch status`, `orch doctor` and the dashboard say so, with what to do; `orch status --json` gives `coordinator.stuck_for`, and the log says where it is.
- The together check did not run for two sessions that changed the same function in ways git merges without a conflict, which no note says either. It does now, where you turned it on, and both sessions hear if their work fails together.
- A contract reason in a note was cut in the middle of a word when a name in it was long. The name is shortened instead.
- An MCP tool call with a NUL character in an argument got an internal error. It is told that the argument is wrong.

### Changed

- `orch doctor` names the other devices that share under your name and a device that shares under two names (records are not signed, so one could be someone else), and whose records the last read had no room for.

## 0.3.0 (16 December 2026)

Team sync: your agents also hear about the branches your teammates push, and theirs about yours, through your repository's own git remote; it is off until you turn it on with `orch team on`. Overlaps are found more often and are wrong less often, TypeScript contracts were measured and corrected, large repositories are indexed faster and where you work, and a long list of bugs is fixed.

After upgrading, run `orch init --agent all` once (or `orch init` for Claude Code alone): the hook script changed. In Codex, trust the hooks again with `/hooks` if it asks. The background process restarts by itself. The record moves to a new schema the first time it starts, so an earlier version can't read it afterwards (see Changed).

### Added

- `orch team`: team sync's first half, for a repository whose remote has a team policy (`.orchestraty/policy.yml`) and people file (`.orchestraty/people.yml`). `orch team init` prints both to start from and `orch team check` reads them; `orch team on` reads the copy in force on the remote's default branch (asking first, since it is a fetch), shows what would be shared, where and when, and asks; a policy that later allows more waits until you agree again. `orch team preview` shows the exact record this machine would send, and what was withheld from it; `orch team task` gives a session a ticket or a task line you confirm; `whoami`, `device` and `off` do the rest. Off by default: a solo user sees nothing new.
- Team sync shares through git. Right after your own successful push to the team remote (git's reflog says when, so no hook is needed and a push git refused sends nothing), the coordinator pushes this device's record to `refs/orchestraty/<you>/<device>`, as a commit in its own shadow repository and with a lease, so it replaces only what this device last saw there; a record with nothing new is not sent. Teammates' records are fetched every two minutes while the coordinator runs (and at its start, and after its own push), with the branches they name, and go through the incoming gate. A failed fetch keeps what was read and waits longer each time, up to an hour. A copied state folder is found when both copies push: `orch team device --new` gives one its own device. While team sync is on somewhere, git's pre-push hook line names the remote and starts the coordinator; run `orch init` again to update the installed hook script.
- With `share.unpushed: true` in the policy, a session whose branch is not on the team remote shares its committed work: the files and Python functions changed from its base to its last commit, read from the commits. What is not committed is never shared. A branch's place on the team remote is where `git push` sends it: a branch made from `origin/main`, which tracks `main`, is not taken as pushed there.
- The overlap rules compare this machine's sessions with teammates' branches, never two teammates' branches with each other: a breaking change on their branch used where you are changing code is strong (read from their commits), a change of yours used where they are changing is told to you, and the same function is medium. A pair where one copy holds the other's commits (your copy holds their tip, or their branch builds on yours) is not compared. Teammates' shared claims take part in O7 and never become claims here.
- Notes about a teammate's branch name them by handle and branch, say the change is committed on that branch and not merged yet, and that nobody on that branch is told from here, so your agent asks you to agree with them; a note about your change used on their branch says their machine tells their sessions once you push it. An overlap with a teammate's claim says when it ends and that it only informs. No note carries a teammate's task line, email, device or session id. `orch status` names a teammate's branch `asha:feat/refunds` in its overlap lines, and merge-order advice `asha's feat/refunds`.
- Notes about teammates arrive as other notes do. Under steer, a breaking change read from a teammate's commits stops the edit it is about, and with wake on it wakes a session waiting for its user. A teammate's shared claim is told before an edit of what it covers, once however often their record is read; it never makes an edit ask or stop, and it is taken back when it leaves their record or its time runs out. git's push line also names the teammates' branches that use what your branch changed.
- `orch status` lists teammates' shared claims under their branch, as informing only, and `--json` gives them in `team.sessions[].team.claims`. The MCP tools answer about teammates in the notes' words: `who_is_changing` lists a teammate's branch and their claims on the file, `check_before_edit` their breaking change and their claims (never hard), and `my_overlaps` names them; a teammate's branch named as `session` is refused. The dashboard names a teammate's branch `asha · feat/refunds`. Where team sync is on, `orch stats` counts teammates' branches, notes by origin and the labels of findings with a teammate's branch, never by person.
- On a host that refuses custom refs (hidden refs, or a pre-receive hook), the record goes to the branch `orchestraty/records` instead, as `records/<person>/<device>.json`, with `[skip ci]` in every commit message; the switch happens on the first refusal and is kept. Two writers pushing there at once both land (each fetches and builds again, up to three times), the branch starts again from one commit past 500, and readers read both stores, the higher seq winning.
- Each branch of the team remote a teammate's record names becomes a session of agent `team`, read from its own commits (never from what the record says of them), one per branch whoever named it. It ends when the branch is merged into the default branch (a merge, a fast forward, or a squash or rebase: merging it would change nothing, or its whole change is a commit there since its base), deleted, no longer named, or stale after `team_stale_days`; it never times out and gets no notes. A branch that also matches a cloud pattern is followed once, as a teammate's.
- `orch team push`, `orch team fetch` and `orch team log`: send this device's record now, read teammates' records now, and list the records this device wrote and what was sent. `orch team off --forget` deletes this device's record ref through the remote's push URL, and `orch uninstall` asks whether to delete it, never anyone else's.
- `orch status` lists teammates' branches under the team block, each with who, its last commit and what its commits changed, and `--json` gains `team.sessions` and `team.fetch`; the dashboard's team card lists them, the MCP `status` tool gives them cleaned, and the Claude Code mod names teammates' and cloud sessions. `orch doctor` says how a push is seen (git's reflog, or the remote-tracking refs where there is none), where records go, a git too old for merge-tree, another machine writing as this device, the last push and fetch, and records sealed under another policy.
- `orch status` and the dashboard show a team block where team sync is on, and `orch status --json --with-lines` adds teammates' confirmed task lines (shown otherwise only on a terminal and in the dashboard); the MCP status tool shows the block cleaned, with teammates' handles but never their devices or labels. `orch doctor` checks team sync where it is on, offline.
- Team notes reach Codex sessions (PostToolUse's additionalContext) and Antigravity sessions (PreInvocation's injectSteps) as well as Claude Code, and withhold a teammate's handle, branch or symbol that carries markup, line breaks, an over-long label or instruction-like text, keeping the note's fixed wording.
- A teammate's work counts as merged once its changes are on the default branch, however they got there: a merge, a squash or rebase merge, or cherry-picks; a revert brings it back. Teammates' branches are compared within about a second per coordinator pass, so local agents' notes never wait on them.
- What a record holds is checked again just before it is sent: a writer the people file no longer lists sends nothing; the Git email on record commits must be a plain address, and the consent prompt names it; absolute paths are withheld from confirmed task lines; and both the sender and the receiver check the remote branch's name against the branch policy.
- The records branch fallback returns to custom refs once the host accepts them, compacts past 100 commits keeping every fresh writer, and is read within the same limits as record refs (64 writers, 4 MiB). `orch team off --forget` turns sync off first, then takes this device's record out of the records branch as well as its ref.
- Whether anyone can read the repository without signing in is asked again weekly with the team fetch: a private policy on a repository found public stops team sync, as it does at opt-in.
- `orch team on --remote` switches to the remote it names.
- `orch ui` shows teammates' committed, unmerged branches in Projects and Sessions, team notes in Activity, and on each repository's Settings card what is shared and who can read it; all of it hidden while team sync is off.
- The README's Teams section (setting up and stopping team sync, what is shared and what never is, annotated `policy.yml` and `people.yml`), help for every `orch team` action, and doctor and status lines that say what is shared and with whom.
- `scripts/two_machines.py`: two machines on one computer through their installed hooks (discovery, the team note in all three agents, an outage, a squash merge); `--remote URL` runs it against an empty private repository on a real host, refusing one that holds anything, and follows its default branch.
- [docs/git-hosts.md](orchestraty/docs/git-hosts.md): GitLab.com, Bitbucket Cloud, Azure DevOps, Gitea and Forgejo: URL forms, the permissions `orchestraty/records` needs, `[skip ci]`, and how to check a host with a throwaway repository.

### Changed

- The first index of a large repository takes a third less time: of a synthetic repository of 200,000 files, the 20,000 the engine reads are indexed in 46 s where they took 68 s, with the same parsed files, hashes and graph. Parsing no longer leaves a reference cycle that keeps a file's syntax tree, body hashes and the call scan do less for each node, the graph's resolver works out each import once, the cycle collector waits while an index is built, and a file with nothing shaped like a route is not walked for routes. `engine/benchmarks/` holds the benchmark and a check that two engines index a repository identically.
- The record becomes schema 6 when the coordinator opens it. Schema 6 only adds tables, for teammates' work read through git and the task lines you confirm with `orch team task` (only those are written in this version), and every row an earlier record holds stays as it was. After that, 0.1.x refuses the record with its "newer Orchestraty" message; to go back, move the record aside, with its `-wal` and `-shm` files. `orch events` knows three new kinds for those records: `team_sent`, `team_withheld` and `team_dropped`.
- The coordinator drops a declaration for a cloud agent's branch, as it already dropped a claim for one: nobody works in that branch here, so there is nothing to declare.

### Fixed

- A host that accepts a record's custom ref but hides it from readers no longer leaves teammates blind: after each custom-ref push the writer fetches the ref back through the fetch URL, and a ref readers cannot see sends the record to `orchestraty/records`. A failed connection keeps the record where it was and sends it again after 30 seconds, doubling after each failure in a row, at most once an hour.
- When the remote refuses `orchestraty/records` too, `orch team log` and `orch doctor` name the branch and say how to allow pushes to it (and force pushes, for compaction).
- The visibility check follows Azure Repos SSH URLs (`ssh.dev.azure.com:v3/...`) to their `https://dev.azure.com/.../_git/...` form and GitLab's `altssh` host to `gitlab.com`, and asks with none of your git settings. URLs shown in status, doctor and push results carry no user name, token, query or fragment; git still uses the remote's URL as configured.
- When the remote could not be reached over ssh (or its path was gone), git's "Could not read from remote repository" was taken for a damaged shadow repository, which was then made afresh: everything fetched (the cloud agents' branches) was thrown away while offline. Only a missing object counts as damage now, and an outage keeps what was fetched.
- Two sessions that changed the same function on lines apart (or made the same change) no longer get an O2: git merges such changes without a conflict. O1 still says both touched the file.
- A call that unpacks a literal, as `f(*(1,))`, counts as that many arguments, so a parameter made keyword-only is no longer taken to break it.
- A route is one app's method and pattern: two separately served apps' `GET /health` never meet, and `/refunds/{rid}` and `/refunds/{ref}` (the same URLs) do. Renaming a capture is no change.
- A method called on a just-constructed object, as `Invoice(...).total(1)`, now reaches its class, so a change that breaks or removes that method is found for this caller.
- `from shop.billing import charge` counts as a use of `charge` even when the file never calls it: once `charge` is removed, or moved to a module the old one does not re-export, that import fails as the file loads, and the session changing the file hears it.
- A function renamed but kept under its old name (`charge = collect`) is no longer taken as removed: its old name's callers break only where the new function no longer takes their arguments. A name bound another way (an import, another value) is a change to review.
- A return annotation changed from one kind of builtin value to another (`-> int` to `-> str`) breaks the calls whose result meets a literal of the old kind in arithmetic only it takes (`subtotal(9) + 1`); other annotation changes stay for review.
- One session moving a function and another editing it where it was now meet in an O2: the edit would be lost in the merge.
- In a repository with more than 20,000 code files, the engine read the first 20,000 in path order, so sessions working past them got no notes about callers there. It now reads first the files sessions change and the `__init__.py` of their packages, then the files that import a changed module (found with one `git grep` for the modules' names), then the changed files' folders and areas, then the rest in path order. When sessions move to other files, the index is built again in the background, at most once a minute, keeping the files it already parsed. On a 200,000-file repository this takes about 25 seconds cold and 11 seconds after a move; `orch doctor` says when a repository is over the limit.
- A hard claim makes every edit of the claimed file or folder ask while it holds, not only the first, also when another note waits in that file's slot. A breaking change that stops an edit under steer still stops it: the claim asks at the next try.
- A new hooked session in a worktree takes it over at once from the plain-git session there, and that session's waiting warnings are withdrawn, so its leftover changes give no misattributed note and no spurious O1.
- A route changed to a computed path no longer makes a strong O5.
- `orch events` records a note as delivered only for the copy the hook took, never before it was written; a step that fails and is read again keeps the other notes waiting, and a session end read again keeps its slots. `--since` with a time the record cannot hold (a huge number, `inf`, `nan`) is refused.
- A line set aside after its session moved to another worktree leaves the session where the record has it.
- `orch status` and `orch ui` show times in local time with their date, `orch status --json` in UTC; the coordinator's start too. `orch status` no longer calls a coordinator killed a moment ago running, and says "1 other function changed".
- `orch ui`'s Activity names the claim a claim note is about, and says a push line is ready rather than that a push went through. The demo tour has its own page.
- A note about a claim gives its end with the date, since a claim can last into the next day. A long note is cut at a word, before the sentence that says what the analysis covers, which now also says that calls at module level are not analysed.
- `orch init` run with a new state folder (`ORCH_HOME`) moves the push line of the repositories the old one watched; a removed `push-to-checkout` hook leaves git's own behaviour in place; git never finds a repository around the state folder or the together check's folders.
- A file an agent names by its Windows short (8.3) path gets the note waiting for its long path.
- `orch` refuses a relative `ORCH_HOME`, which put a state folder in each folder it ran from.
- A remote whose HEAD names a branch it does not have no longer makes every cloud-branch fetch fail: its `main`, else `master`, stands for the default branch. A token in a remote's URL stays off the fetch's command line.
- The MCP tools: `check_before_edit` names the functions another session only added, a damaged record is said in the tool's answer, a second release of one claim says it is already released (the dashboard answers 409), and `orch mcp` ends quietly when the client closes its output.
- `orch ui` answers 400 to a body holding a string that is not text, instead of dropping the connection.
- The Claude Code plugin's hooks run when `plugin.txt` has Windows line ends or no last newline, and when `ORCH_HOME` starts with `~`.
- `orch init` refuses a settings file whose `hooks` is not an object of lists, before writing anything, instead of a traceback or a dropped entry.
- `--days` runs from 1 to 3650: `orch stats` and `orch feedback` crashed past that on Windows.
- SECURITY.md says that `orch config wake` and the dashboard's wake switch change the hook entries at once, with a backup.
- `orch handoff`'s packet for a session that shared its folder with another lists as not committed only the files that session changed, not the other's; a `--task` of several lines is kept as one line, so it no longer breaks the packet's Markdown with a heading or a code block of its own.
- An O7 note names what the other session declared or claimed: a claim on the folder `pkg/` is no longer told as a claim on the file `pkg/x.py` you declared in it, nor a declared file as the one function in it you named. `orch status --json` gives such an item as `named` in the finding's `detail`.
- On Windows, input redirected from NUL (`< NUL`) no longer counts as a terminal: `orch init`, `orch claim`, `orch feedback` and the other commands that ask say there is no terminal to ask in, instead of asking and reading the end of the input.
- `orch handoff --out FILE` refuses a FILE that exists before it runs `--tests`, which can take minutes, not after.
- `orch stats --summary --out FILE` and `orch feedback --out FILE` refuse a FILE that exists, as `orch handoff --out` does, before showing anything or asking for a comment; they saved over it without a word.
- `orch resume`'s dry run and its question before starting show the one line a `.cmd` or `.bat` agent gets on Windows as it is, however long the state folder's path, not as `<the packet: N characters>`.
- `orch label --why`, `orch missed` and `orch feedback`'s comment say so when your words are cut to their limit (500, 2000 and 4000 characters), and how long they were; they were cut without a word.
- `orch init` says that the push line looks at the worktree, whose changed functions still have callers on their old form, not at the commits being pushed; it said "when this push leaves callers ... behind".
- `orch status --json` and `<state>/status.json` give the moment they describe as `as_of`, and `docs/status-json.md` says that the file's `seconds_since_last_event` counts to when it was written, not to when it is read; it called the file the same object, counted to the moment of the call.
- Notes keep the letters and digits of any script in the names they give: a file, function or worktree named `größe.py`, `合計` or `नमस्ते` was shown with each such letter made `?`, so the agent could not find it. Control, direction and space characters, symbols and markup are still left out.
- `orch doctor` run while a hook was starting the coordinator took that coordinator for the one it started itself, stopped it, and could wait some 30 seconds more for its own, which had found the lock taken. It stops only the coordinator it started, and leaves one a hook started meanwhile running.
- `orch init` with a state folder it cannot use, a file in its place or a folder it cannot write, says so and exits 2 before changing anything, where it ended with a traceback; a new copy of the mod that cannot be made leaves the one it had in place, where that one was deleted first.
- `orch restore` deletes a settings or hooks file `orch init` made once nothing but Orchestraty's entries was in it (and its `.claude` or `.agents` folder, when left empty), for every agent and with `--project`, where it left a file of `{}`, untracked in a worktree; `orch uninstall` deletes such a `{}` an earlier `orch restore` left.
- `orch coordinator run` while another runs says so, with its process id, instead of exiting 3 without a word; `orch coordinator stop` makes no state folder to say none is running; `--wait` takes 0 to 3600 seconds, not a negative number.
- `orch watch` and `orch unwatch` given a file act on the repository holding it, where watch said "cannot be followed: it is not a folder" and unwatch that it was not watched; a path that is not there is said to be missing. `orch watch` in a linked worktree names the repository, not the worktree.
- `orch init` run again lists only what it will change (a hook script or copy of the mod of another version to replace, entries to add, a file to back up) and then says what it changed: it listed hooks to add and a backup to take that it would not, and said "nothing changed" after it had replaced the hook script. With nothing to change, it says so and asks nothing.
- `orch mcp --config claude` says the server is tested with Claude Code, as the README does, where it said "not yet tested with the real agent"; it still says so for Codex and Antigravity.
- The together check (and `orch handoff --tests`) reads its command's output as UTF-8 and, on Windows, a line that is not as the ANSI code page, which Python and most programs write a pipe in: an `é` came out as `�`. Escape sequences (colours, titles, links) go whole, where `[31m` was left of each, which also kept a coloured `FAILED` line's error and test out of the note.
- Cloud branches: after `orch remote on --remote <another>`, the branches of the remote followed before end at the next pass, as "another remote is followed now", where they stayed live until the other remote's first fetch (and on if it failed) and then ended as "the branch is gone"; a branch no pattern matches any more ends as "no branch pattern matches it now", not as gone.
- A failed cloud-branch fetch shows the line of git's message that says what went wrong (`'…/x.git' does not appear to be a git repository`, `Permission denied (publickey)`), where it showed git's last line, such as "and the repository exists.".
- With `orch ts on` on Windows, the TypeScript compiler runs when the worktree's path holds `&`, parentheses or another of cmd's own characters: those parts of its command line are quoted now, where cmd split the line and the compiler never ran.
- The engine's command line (`python -m orch_engine.check`, `orch_engine.context`): the complexity label names the `--complexity-threshold` given, where it always said 5; the most depended-on files, the complexity hotspots and the public surface come in one order, ties by name; and what they print is ASCII, so no em dash comes out garbled on a Windows console.
- `scripts/smoke.py` and `scripts/real_day.py` say in a line that the run failed when a step breaks in another way than they check for (a timeout, a file that is not there), where they ended with a traceback.
- Building the package no longer prints setuptools' three "Package would be ignored" warnings for the mod's and the dashboard's data folders: the build is told that `package-data` names every data file. The sdist and the wheel hold the same files as before.
- `orchestraty.helper.Orchestraty()` never raises, as documented: a `cwd` or `state` that is not a folder path (None, a number, a null character) made it raise TypeError or ValueError; such a session now answers None to every call. Its docs say that an agent's name keeps only ASCII letters, digits, `-` and `_`, 32 characters in all.
- `engine/README.md` says that the engine's MCP server needs the `mcp` package, which no extra installs (it named an `mcp` extra there is not), and that the engine's command-line tools keep their cache in `~/.orchestraty/cache` (or `--data-dir`), not in `.orch_cache`.
- A spool line cut off half-way (a hook killed while it wrote, a full disk) no longer takes the next event with it: the next hook's line, appended to the cut-off one, is read, and only the cut-off part is dropped.
- A session that claims again what it already holds (`orch claim`, the MCP tool, the dashboard) refreshes that claim, its end and whether it is hard, where each repeat made a claim of its own and gave every other session another note about it.
- `orch init`, `orch restore` and `orch uninstall` write an agent's settings or hooks file as it is written: its line ends (CRLF stays CRLF), its indentation (a tab, four spaces) and its byte order mark, where they rewrote it with LF, two spaces and no byte order mark.
- `orch ui` answers HEAD as GET without the body, where it answered 501, and a HEAD of the one-time link does not use it up; an HTTP/0.9 request (no version, so no headers) gets no answer, where it got a bare body with none of the security headers (or, on Python 3.13, made the request fail), and a request line that cannot be read is answered with them.
- `orch ui --demo` removes the temporary folders earlier demos left when their process was killed (nothing removed them): a demo holds its sandbox's lock from the start, and the next demo removes the folders whose lock no process holds.
- TypeScript contracts (`orch ts on`), measured on a labelled sample of two-session scenarios, in two rounds of fixes. First: on the forty the fixes were made from, the findings that are right went from 13 of 16 to all of them, and those found from 13 of the 19 expected to 18 with the source and all 19 with the compiler; on twelve written after those fixes, from 6 of 7 right and 6 of 9 found to 8 of 9 and 8. Second: on twenty common refactors none of those covers, from 4 of 5 right and 4 of 12 found to all 12 right and found, on both paths; the twelve held out from the first fixes now have 9 of 10 right and all 9 found; on twelve written after the second fixes, all 4 findings are right and 4 of the 7 expected are found.
  - Parameters reordered, or a new one placed before the others, are a breaking change. A reorder read as types changed, for review, and `from` and `to` swapped as no change at all.
  - A parameter whose type now holds another kind of value (`string` to `number`) breaks the calls that pass it. A return type that does breaks the calls whose result meets arithmetic or a comparison with a number, or a member the new kind lacks (`subtotal(prices) * 1.2`), and not `` `${subtotal(prices)}` ``.
  - A breaking change to an interface a function takes, as a required property added, reaches that function's callers, who pass an object without naming its type.
  - A change to one method or property of a class or an interface, an enum member or a namespace's export is told only to files that name it, and an overload removed only to files whose calls pass as many arguments as it took.
  - `export { collect as charge }`, with `collect` exported too, no longer reads as `charge` removed. In source, an overloaded function's implementation is no overload of its own, as in its declarations.
  - A function made async (a return type that is now a `Promise`) breaks every call of it. A return type that may now be `undefined` or `null` breaks a call whose result meets arithmetic, a member without `?.`, or a place that takes no `undefined`; not `` `${f()}` `` or `f() ?? 0`.
  - A return type of another kind also breaks a call whose result is compared with `===` to a literal of the old kind (`subtotal(prices) === 0`), returned, given a declared type, or passed to a function of the same file that takes the old kind.
  - A parameter that took an array made a rest parameter of it (`subtotal(...prices)`) breaks the calls that pass the array. A method made a getter, or a property made a method, breaks the files that name it; a method made an arrow function property is compared by its signature, also in source.
  - An export moved to another module that its old module re-exports with `export *` is no longer read as removed, and a file that re-exports a removed export by name (`export { cents } from "./money"`) gets the O4.

## 0.1.5 (23 November 2026)

Every agent's sessions land in the project they work in, and you can see whether each agent is connected. A session that starts in a folder holding a git repository moves to that repository at its first edit there, Antigravity's current edits are read, and a git failure is reported instead of hidden. `orch init --agent all` sets up Claude Code, Codex and Antigravity together, and `orch ui`'s dark theme is black with red accents.

After upgrading, run `orch init --agent all` once (or `orch init` for Claude Code alone): the hook script changed. Then, in Codex, review and trust Orchestraty's hooks with `/hooks`; Codex runs none until you do. The background process restarts by itself.

### Fixed

- A session that started in a plain folder and then edited a git repository below it stayed with the folder, whose snapshot also took in the repository's files, so the repository never showed it. It now moves to that repository at its first edit there, as a session already moved to another worktree of its own repository; its claims and declarations in the folder end. A folder's snapshot leaves out git checkouts inside it.
- Antigravity's write_file and edit_file name their file as `Path` in its current version, so those edits were missed; `Path` is read beside the earlier fields.
- With several workspace folders open in Antigravity, the session went to the first. It now goes to the one that is a watched git repository, and a shell command's folder (`Cwd`) helps place it.
- Codex's apply_patch paths are read against the tool's own folder when the event gives one.
- When git is missing or fails on a checkout, Orchestraty says so (`orch watch`, `orch doctor`, the dashboard) instead of following the checkout as a plain folder. A folder without git is still followed with no git installed.

### Added

- `orch init --agent all` sets up Claude Code, Codex and Antigravity together.
- Agent connections: `orch init`, `orch doctor`, `orch status` (when no session is live) and the dashboard (Settings, the empty pages, and Home when something needs attention) say for each agent whether its hooks are set up, whether an event from it has reached a project yet, and why one could not be placed: the project isn't watched or is excluded, git failed, or the folder is too large to follow. Codex runs no hook until you review and trust it (`/hooks`), which shows as waiting for a first event. For this the record keeps one receipt per agent: the time of its last event and a reason, never a session id, path or payload.
- The ordinary-day check before each release also runs the installed Codex and Antigravity hook commands, and checks that a note reaches each in the form it reads.

### Changed

- `orch ui`'s dark theme is black, with the brand's red for accents, instead of wine red.

## 0.1.4 (22 November 2026)

Upgrades need no extra step from now on: the background process gives way to a newer version by itself, and the dashboard says when anything still runs an earlier one. In `orch ui`, Refresh now says what it found, and the buttons have a new shape. An ordinary-day check now runs before every release.

After upgrading from 0.1.3 or earlier, run `orch init` once: it restarts the earlier background process, which does not know to restart itself. The hook script is unchanged.

### Fixed

- After an upgrade the background process went on running the earlier version until someone ran `orch coordinator stop`, so the new version's behaviour (a project without git, say) did not show. It now notices another Orchestraty installed and gives way within a minute (the next agent event starts the new one), and `orch init` restarts an earlier one at once and says so.
- A dashboard left open across an upgrade says so: "Orchestraty X is installed. This dashboard still runs Y", and the same when the background process is still the earlier version. A second `orch ui` beside an earlier dashboard names it and starts the new one on another port.
- A plain-git session whose worktree folder was deleted stayed live, and the coordinator logged an error for it every few seconds; it now ends ("its worktree is gone").

### Added

- `scripts/real_day.py`: an ordinary day on the built wheel, run in CI and in every release beside the smoke test, on Windows, macOS and Linux.

### Changed

- Refresh in `orch ui` shows a striped bar under the top bar while the background process looks at everything again. Its message stays meanwhile, then says what the pass found: how many projects and live sessions, and how many new sessions. When the background process isn't running, the message says so.
- `orch ui`'s buttons have two corners cut on the diagonal, as the arrows in the Orchestraty mark run, instead of rounded corners. Keyboard focus shows as a thicker edge inside the shape.

## 0.1.3 (22 November 2026)

One `orch init` for the whole computer: every project your agents work in can be followed from then on, with or without git, and the dashboard has one address and a Projects page.

After upgrading, run `orch coordinator stop` (the next session starts the new version), then `orch init` once: it asks whether to follow every project (or run `orch config track on`). The hook script is unchanged.

### Added

- One `orch init` for the whole computer: run from any folder, it asks once whether to follow every project your agents work in from then on, and offers to set up Codex and Antigravity when they are on the computer. Nothing needs running per project. `orch unwatch` in a project leaves it out; `orch config track on|off` changes the choice later (`watch_all` in `config.json`). A config written before this follows only the projects watched, as before.
- Folder projects: a project folder without git is followed too, through Orchestraty's own snapshots of its files in the state folder (`folders/`), never written into the project and needing no git at all. Its sessions, what each changed, contract changes, notes before an edit, callers left behind at the end of a turn and the same-file and same-folder overlaps all work; the push line, merge order and cloud branches need git. Never the home folder, a drive's top folder or the state folder. `orch status --json` gives each project's `kind` (`git` or `folder`), and a folder project's base as `snap:<id>`.
- `orch ui` at one address, http://127.0.0.1:47392 (a free port when something else holds it). Run again from any folder while it runs, it opens the one already running through a new one-time link, instead of starting a second dashboard.
- A Projects page in `orch ui`: every project, git or not, with its live sessions and open overlaps; a click shows that project, and the switcher at the top follows. Settings has the "Track every project" switch.

### Changed

- A session in a folder without git, which was passed over, is now named as not watched (with a Watch button in `orch ui`) when following every project is off.

## 0.1.2 (21 November 2026)

Fixes from testers' feedback: every agent session shows in `orch status` and `orch ui`, and within about a second (a session started outside a watched repository, sessions in a repository that is not watched, and a coordinator slowed down by many worktrees).

After upgrading, run `orch coordinator stop`: the next session starts the new version, and `orch doctor` says when an older one still runs. The hook script is unchanged, so `orch init` need not run again.

### Fixed

- A session that started outside a watched repository (in a parent folder, say) was passed over for its whole life, even once it worked in a watched one. It now counts from its first step there: a line from another folder, or one naming a file in a watched worktree, gets it another look.
- With many worktrees (the Claude desktop app keeps one per session) a new session could take a minute or more to show in `orch status` and `orch ui`: every few seconds the coordinator looked at every worktree in one pass, idle ones too, before it read any new event. A worktree that stays the same is now looked at less often, down to once a minute, each pass looks at a share of them, and the merge base of a new one is worked out once; a new session shows within about a second.
- `orch ui`'s settings gave `orch together on "<command>"` for the together check, which does not set the command; they now give `orch together set "<command>"`, then `orch together on`.

### Added

- `orch status` and `orch ui` name each repository that is not watched where agent sessions work now, and how many, so their sessions are not silently left out: `orch status` gives the `orch watch` to run, and `orch ui` a Watch button. Only the repository's folder and the count are kept, by the running coordinator (`unwatched.json`); nothing goes into the record. `orch status --json` has them as `unwatched`.
- A Refresh button in `orch ui`'s top bar (and in Ctrl+K): the coordinator looks at every worktree again at once.

## 0.1.1 (19 November 2026)

Fixes from an external audit of 0.1.0, in three parts: the notes are right (findings worked out again after every change that matters, no false or missed notes, nothing lost across a restart), no session's words reach another (what agents declare, the MCP tools' answers, notes and the hook's payload readers hold names only), and install and lifecycle leave no mess (uninstall, settings files that cannot be written, a moved state folder, git hooks, a damaged record, output through a pipe).

After upgrading, run `orch init` again, and `orch init --agent codex` or `--agent antigravity` for those agents: the hook script changed, and `orch doctor` says so until it is replaced. Codex asks you to trust its hooks again in `/hooks` when their lines change.

### Fixed

- `orch uninstall` keeps the state folder, says why and exits 1 when a settings file could not be written or still runs the hook script (a link it leaves alone), any step failed, or the coordinator did not stop. Before, it removed the folder anyway (on Windows only part of it, when the coordinator did not stop) and those hooks then exited 2, which Claude Code treats as blocking. A repository git refuses as another user's (its safe.directory check) is now a step that could not be done, not a traceback, and with `--keep-state` a linked file that still runs the hook script gives exit code 1, not "Nothing of Orchestraty's is left". Run it again once the cause is fixed. It also takes out a push line whose folder is gone, which left git running none of the repository's hooks.
- `orch init`, `orch restore` and `orch uninstall` refuse a read-only settings file, or one another program holds open, with a message (exit code 2 for init and restore) instead of a traceback, and leave no `settings.json.orch-tmp` beside it.
- `orch init` after a change of `ORCH_HOME` (doctor's fix for a state folder in OneDrive) takes out the hooks and the mod the earlier folder's init added, for Claude Code and Codex, and says so first; `orch doctor` flags them, `orch uninstall` takes them out too, and `orch restore --from-backup` leaves them out of the copy it puts back and says so (once the earlier folder is deleted, they would exit 2 on every event). For Codex that includes a folder whose path has an apostrophe, and one whose hook script is gone; for Antigravity, `orch restore --from-backup` leaves an earlier folder's hook out too. The state folder's copy of the mod no longer keeps a read-only attribute from its source, which kept that folder from being deleted. Before deleting the earlier folder, run `orch init` (or `orch unwatch`) in each repository it watched, so the push line moves too.
- `orch init --project` for Claude Code offers the `.git/info/exclude` line SECURITY.md describes (an exclude file it cannot write is said, and init goes on), and `orch uninstall` takes it out again. It takes out every line `orch init --project` added, for Claude Code and Antigravity and in every folder, where it took out only the last one; where nothing else in the file changed it is put back byte for byte, and one `orch init` made is deleted.
- The first `orch init --agent codex` or `--agent antigravity` with a state folder whose path has spaces writes the short-path line that cmd and PowerShell both run (it wrote a PowerShell-only line, and the next init rewrote it). On a volume with no short names the path goes in double quotes. While the state folder is new, `orch init`'s plan shows the long path and says that it is written in its short form. A Codex install whose line changes needs trusting again in its `/hooks`.
- `--python` refuses a program that does not run as Python 3.10 or later (`orch.exe`, say, which made every hook exit 2), and an empty value.
- The push line keeps a `core.hooksPath` written with `~` running as git resolves it, and a relative one (husky's `.husky/_`, `.githooks`) relative, so each worktree runs its own copy of those hooks, as git does (it ran the copy in the worktree where `orch init` ran, and none once that worktree was gone). Taking it out no longer copies a value from your global git config into the repository's: a push line added by an earlier version, which did not record where the value was set, gets back only a relative value or one inside the repository. A `core.hooksPath` set for one worktree only (`git config --worktree`) is refused, since git reads it first and the push line would not run there, and taking the push line out unsets the repository's value whatever one worktree reads.
- Every hook git runs from the repository's earlier hooks folder, ones added after `orch init` included, still runs with the push line. Each costs a shell start, whether the folder has that hook or not: measured on Windows (git 2.53), a `git commit`, which runs four hooks, took about 105 ms more than without the push line (about 170 ms against 65), and a checkout about 25 ms more. `orch doctor` names the few hooks it passes through only once `orch init` runs again (git's hook names only: a README or a helper script in that folder is not one), a push line that runs a hook script that is gone (after a change of `ORCH_HOME`, each push printed an error) and a push line folder that is gone while `core.hooksPath` still names it (no hook ran). `orch init` in a repository that has the push line writes it again, with this state folder's hook script, and rebuilds a folder that is gone (in front of `.git/hooks`, without a traceback); it rewrites only its own scripts, so a hook a hook manager (lefthook) wrote into that folder is left as it is.
- One spool line the record cannot store (half of a surrogate pair, from a file name a model chose) is set aside alone, and the lines read with it are kept; a step the record itself fails, or that runs out of memory, is read again in full. Before, the whole batch of every session's events was lost. The hook script now leaves such a field out and keeps the event (run `orch init` again to update the installed copy).
- A coordinator that cannot open its record (not a database, damaged, a folder, no access) says why once in `coordinator.log`, naming the record, exits 6, and no hook starts another for a minute (it started one every 5 s, silently). One whose record opens but then fails every step (read-only, damaged further in, a full disk) leaves after 20 steps in a row, exits 5, and holds the hooks off the same way. `orch status`, `orch findings` and `orch events` print one line pointing at `orch doctor` instead of a traceback. `orch doctor` checks that the record opens, reads whole and is not read-only, names the record itself when it cannot open it, and says to move a damaged one aside, not to run `orch init`; the coordinator it starts as a test no longer holds the hooks off when it fails, and no longer passes when it fails to open the record just after doctor saw it start.
- `orch doctor` reports a state folder it cannot write to at once on Windows, where it hung, and one where files can be made but not deleted as that; it removes the probe files such a folder kept once it can.
- The together check's command finds no git repository around its folder, even when the state folder is inside one (a home folder kept in git, say), unless the state folder's path has a `;` on Windows or a `:` elsewhere, where git splits `GIT_CEILING_DIRECTORIES`.
- On Windows, `orch status`, `findings`, `events`, `label`, `claim`, `init`, `doctor`, `uninstall` and the other commands no longer end with a UnicodeEncodeError when their output goes to a pipe or a file (as in an agent's shell) and a name, a path or a together check's line has a character outside the ANSI code page. Such output is now UTF-8, like the files orch writes; a terminal keeps its own encoding. Before, `label`, `claim`, `release`, `watch` and `handoff` did their work and then failed, `unwatch` left the push line in the git hooks, and `init` skipped the push-line question. `--json` output stays ASCII.
- `orch ui` reads its own cookie by name: another cookie that a web app on 127.0.0.1 set (a JSON value, a space, a name alone) no longer makes every request a 403.
- The MCP tool `declare` takes only paths of the worktree (or a new one in a folder that is there) and function or class names, and the coordinator drops any other declaration, so an agent's free text, line breaks or terminal escapes no longer reach another agent's notes, `who_is_changing` or `status`. Other sessions' declarations reach the `status` tool and `my_overlaps` cleaned, and `orch status` and `orch events` no longer print control characters. `who_is_changing` for a function says what was done to it, names the right file, does not count the caller as another session and refuses a blank name; `claim`'s refusals read whole.
- The MCP tools' `session` argument names only a session working in the server's own worktree, or in a worktree inside it (where Claude Code puts a desktop worktree session's, whose server it starts in the main checkout): an agent can no longer end another session's claim, claim or declare in its name, or read its task line by naming a session elsewhere. `session` also takes the absolute path of the agent's folder, and with several sessions there the tools ask for it instead of guessing. A server started outside any worktree still answers the questions, without task lines, and refuses `declare`, `claim` and `release`.
- Names in notes keep no `<` or `>` (only a nested function's `<locals>`), so a branch or folder name can no longer open or close a tag in another agent's context.
- A note about two sessions changing one HTTP route (O5) shows a route's path only when it is made of a path's characters and parameters; any other path, which the other session wrote, is left out, and the note says where the route is declared. The MCP tools `status` and `my_overlaps` show it the same way.
- The together check's note names the error and where it happened (`fails with TypeError at tests/test_a.py::test_x`) and no longer quotes the line of output, which the other session's code can write; the MCP tool `status` gives the same. `orch status` still shows you the whole line, now with no control or format characters.
- The MCP tool `status` cleans every name another session controls, as notes do: branches, worktree folders, changed files and functions, claims, findings and merge-order entries, cloud branches; of a TypeScript run's or a cloud fetch's error it keeps only Orchestraty's own words. A session id from an agent's event is only accepted as letters, digits, `-` and `_`. `orch findings` and `orch label` print no control characters.
- The together note names the error and the test only where a test runner names them (`FAILED tests/a.py::test_x - TypeError: ...`, `a.py:5:`), never from words in a test's own message. An O5 note shows Flask's and Django's route parameters in braces (`/users/{int:uid}`), so no note holds a tag-like word. `who_is_changing` answers for any name the record holds again (a non-ASCII one, a nested function's), and `declare` names the new folder to declare for a file in new folders.
- The hook script now reads each field only from the event's own top-level fields: an edit tool's file from the tool's own input, a Codex patch's files from the patch itself, and Antigravity's tool from toolCall's own name. A field of the same name inside a tool's arguments or output can no longer be stored in the spool or the record, or stand in for the session, folder, tool, edited file or Stop flag. Before, an Antigravity argument called `name` could be recorded as the tool, which also missed the edit; text in an apply_patch result that looked like a patch header was recorded as an edited file; and a payload missing a top-level field took it from inside the tool. Reading a payload costs time in proportion to its size, a 5 MB tool result some tens of milliseconds; a payload that starts with a byte order mark is read, and a Codex apply_patch whose input is the patch itself names its files. Run `orch init` again to update the installed hook script (`orch doctor` says when it is another version's).
- Findings are worked out again whenever a session's changed Python files change (and its TypeScript and JavaScript ones, with `orch ts on`), even when no line or signature moves. A call changed in place to a form that breaks now opens its finding and its notes, a call fixed in place resolves it, and the push line, merge order and the together check follow.
- A Python file caught mid-edit with a syntax error, or grown past 2 MB, or not readable for a moment, no longer counts as having all its functions removed, which gave false strong O4 and O6 notes (and could give a false O5). It is not compared until it reads whole again: it stands as the session's copy last showed it, else as its base commit has it, and `orch status` lists it (`changes.not_compared` in `--json`). The record's schema is now 5: an earlier version cannot read it, so going back to 0.1.0 needs the record (`record.sqlite` in the state folder) moved aside first. A coordinator that meets a record a newer Orchestraty wrote now says so in its log, and `orch doctor` says to upgrade or move the record aside.
- Making a plain method a staticmethod or a classmethod, or back, now flags only the calls made on the class (`Cls.m(obj, ...)`, or `cls.m(...)` in a classmethod), not calls on an instance, which still work; a staticmethod made a classmethod, or back, breaks no call. Before, every caller got a false strong note. The engine's calls edges now say whether each call is made on the class (`on_class`), and its cache version is now 5, so each base commit's index is built once again after the upgrade.
- Stopping or restarting the coordinator (`orch coordinator stop`, an upgrade) no longer forgets the files each live session had changed, so open findings stay open and waiting notes are not taken back; `orch status`, merge order and handoff stay right. A session back after it timed out or ended keeps its changes too, and a session that moves to another worktree takes none of its old folder's files with it.
- Callers left behind (O6), the end-of-turn note and the push line keep a caller that a session changed but left on the old form: a caller counts as updated only when its calls, in the copy of the session that changed it, no longer break, judged by what a call written for the new form could not do (pass a name that is gone, leave out a new parameter, pass more arguments by position than the new signature takes), and a call left to a removed function always breaks. Where a call's arguments cannot tell the old form from the new (a reorder, a change of binding, a function made async), and while that copy is still being indexed, a change of the caller still counts. Before, any change of the calling function counted, even one in a worktree without hooks.
- When the notes for one hook came to more than 9,000 characters, the text was cut mid-note and every note was counted as delivered, so the cut ones never reached the agent. A hook now hands over whole notes only, says how many more wait, and the rest come with the next one; a hard claim's note, or with steer on a strong finding's, leads, so an edit that waits or stops says why.

## 0.1.0 (9 November 2026)

Phase 1, on top of the coordination core already in place (the hook script and its installer, the background coordinator and its record, the live map, the overlap rules O1 to O4 and O6, notes written in advance, the push line, steer and wake, `orch status` and the Claude Code mod).

### Added

**Agents and integration levels**

- Codex and Antigravity adapters: `orch init --agent codex|antigravity` and `orch restore --agent`; notes in each agent's own form, only at the events where it can take them; `orch status` says what each session's agent cannot be told. Built; not yet tested with the real agents.
- `orch mcp`, an MCP server over stdio that answers from the record (`who_is_changing`, `check_before_edit`, `my_overlaps`, `status`, `declare`, `claim`, `release`), and `orch mcp --config claude|codex|antigravity`, which prints how to register it.
- The two-call helper for agents you build yourself, in Python (`orchestraty.helper`) and TypeScript (`helpers/typescript`), and an example agent in `examples/homemade-agent`.
- Cloud agents' branches, opt-in with `orch remote on`: fetched read-only into a shadow repository and compared with your sessions as plain-git sessions; `orch status` shows them in a group of their own.
- A Claude Code plugin (`plugins/claude-code`) with the hooks, the mod, the MCP server and a skill, listed in the repository's own marketplace; `orch init`, `orch restore` and `orch doctor` know about it. Built; not yet installed in a real Claude Code session.
- A VS Code and Cursor extension (`editors/vscode`) that shows the sessions and overlaps of the workspace's repository in a status bar item and a panel. Built and unit-tested; not yet tried in the editors.

**Findings and notes**

- Rule W1: two sessions working in the same folder.
- Rule O5: two sessions changing the same HTTP route (FastAPI, Flask and Django routes, read from the syntax tree by the engine).
- Rule O7: the work two sessions declared or claimed overlaps.
- Claims: `orch claim`, `orch claims` and `orch release`, which reach other sessions before they edit what is claimed; a hard claim makes the edit wait for its user's answer, where the agent can ask.
- TypeScript contracts, opt-in for each repository with `orch ts on`: the exported API from the compiler's declarations, or from the source when the project does not compile; their notes say they are heuristic.
- The together check, opt-in: two overlapping sessions' work merged in a scratch copy and run with your own test command.

**Handoffs and merging**

- `orch handoff` packages a session's work; `orch resume` starts an agent on it in a new worktree.
- Merge-order advice, in `orch status` and `orch merge-order`.

**Seeing it**

- `orch ui`, a dashboard in your browser for trying Orchestraty: served on 127.0.0.1 only, through a link that works once, read-only toward the record. `orch ui --demo` plays the whole loop with two scripted sessions in a temporary sandbox.
- From `orch ui` you can label a finding real, harmless or false, claim a file, folder or function for a session and release a claim (each written to orch's spool, as the commands write them), and run `orch doctor`'s checks. In `orch ui --demo` these are recorded at once too.

**Measuring and feedback**

- `orch findings`, `orch label` (real, harmless or false) and `orch missed`.
- `orch stats`: usage week by week, with an acted-on proxy, notes per session per day and what was held back; `--summary` gives counts only.
- `orch feedback`: the stats summary and your own comment, shown first and sent nowhere.
- `orch events`: the record's changes as a stream.

**Installing and removing**

- One distribution, `orchestraty`: the `orch` command and the engine in one pure-Python wheel with no dependencies.
- `orch doctor` checks what Orchestraty needs, with a fix for each problem.
- `orch uninstall` takes out everything Orchestraty added, puts back the settings files `orch init` backed up where nothing is lost, and asks before removing its state folder.

**The record**

- Schema 2 keeps labels and missed-note reports; schema 3 logs every change and keeps declarations; schema 4 keeps claims. An older record is brought up to date when it is opened.

**Repository**

- CI builds the sdist and the wheel and smoke-tests the wheel on Windows and Linux (and macOS in the weekly run); it tests the TypeScript helper, the TypeScript contracts and the editor extension with Node.
- A release workflow that builds, smoke-tests and drafts a GitHub release. Publishing to PyPI is off until the owner turns it on.
- `scripts/first_note_timing.py` times install to first note on a large repository.
- The rules page (`docs/rules.md`), the agents' test results (`docs/agents.json`) and the README table generated from them, a guide for trying Orchestraty (`orchestraty/docs/beta.md`), `SECURITY.md` and `CONTRIBUTING.md`.

### Changed

- `orch ui` is redesigned around what needs you: a home page with the strong overlaps first, overlaps and activity in plain words with the note each agent read, sessions, claims, merge order, settings grouped with an explanation each, a search-and-run palette (Ctrl+K), neutral light and dark themes, and the demo as a side tour that leaves the page visible.
- `orch ui` follows the Orchestraty design system: the Paper and Wine themes, Doppio One in one weight (shipped with the page, under the SIL Open Font License), the Inbound logo, commands as pills with a Copy button that says Copied, and machine output on a terminal ground. One primary button a screen.
- Orchestraty is licensed under the Apache License 2.0.
- Steer stops an edit only for a strong finding's note; every other note only informs, in steer mode too.
- A note still waiting for its agent follows its finding: when another session updates a caller, the note about callers left behind names only the ones still left.
- TypeScript contracts count a use inside a template literal's `${...}`, such as `` `${price(amount)}` ``.
- `orch doctor` says when a repository has more files than the engine reads (20,000 of a commit, in path order), and from which file on they are left out.
- When two sessions change the function that handles an HTTP route they both changed, the agents hear once, through the route's finding, not twice.
- `orch claim` run right after a session starts waits up to 3 seconds for the coordinator to record it, instead of saying no live session works there.
- `orch doctor` says when the running coordinator is another version, one that started before an update, and how to restart it.
