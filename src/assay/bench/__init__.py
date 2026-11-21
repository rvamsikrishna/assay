"""The benchmark: Assay's review measured against AACR-Bench (`assay bench`).

AACR-Bench (Alibaba, Apache-2.0) is a set of pull requests on public GitHub repositories with
review comments that experts checked. `fetch` downloads a pinned copy, `run` reviews a slice of
its PRs with the normal pipeline pinned to the labelled commits, and `score` has a judge model
match Assay's findings to the reference comments, as the dataset's own evaluator does.

Everything happens in a scratch data folder (`guard.check_scratch`), never the user's own, and
nothing is ever posted to GitHub.
"""
