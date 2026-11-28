"""The follow-up review: what happened to the comments you posted, and what is left.

- `ledger`: where each posted comment stands (fixed, still open, settled...), the author's
  replies to it, and the remaining count;
- `points`: points you type for the model to check against a finished analysis; the ones
  that hold become findings with draft comments;
- `asking`: one tool-using question with a JSON answer, used by `points`;
- `sources`: which findings came from your points, for tracking to carry them forward.

Nothing here posts.
"""
