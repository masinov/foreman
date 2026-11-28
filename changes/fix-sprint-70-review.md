A task whose cut-off step cannot be checked is never trapped

- A range that still cannot be checked is accepted by a person's next Unblock, a cancel, a mark done or a reopen, and the person's event records it as `accepted_unchecked`. Before, every Unblock and Cancel refused, and only `task delete` got the task out.
- A cancel is never refused for what the checks find: a cancelled task merges nothing, and the finding is recorded.
- A task whose worktree is gone has its commits checked alone, instead of the check failing.
