"""The follow-up review: what happened to the comments you posted, and what is left.

- `ledger`: where each posted comment stands (fixed, still open, settled...), the author's
  replies to it, the remaining count, and whether the PR looks ready to approve;
- `points`: points you type for the model to check against a finished analysis; the ones
  that hold become findings with draft comments;
- `replies`: the follow-up review itself: re-analyse if there are new commits, then ask the
  model whether each reply to your comments holds;
- `asking`: one tool-using question with a JSON answer, shared by the two above;
- `sources`: which findings came from your points, for tracking to carry them forward.

Nothing here posts. Replies you write go out with your next post (github.posting).
"""
