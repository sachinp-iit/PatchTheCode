"""Pull-request branch naming: stable per fix, distinct across attempts."""

from patchthecode.remediation.branch import branch_name


def test_branch_name_is_stable_for_the_same_incident_and_diff():
    diff = "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y\n"
    assert branch_name("payments:1", diff) == branch_name("payments:1", diff)


def test_branch_name_changes_when_the_fix_changes():
    first = branch_name("payments:1", "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y\n")
    second = branch_name("payments:1", "--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+z\n")
    assert first != second


def test_branch_name_has_a_readable_prefix_and_digest():
    name = branch_name("payments:1", "diff")
    assert name.startswith("patchthecode/payments:1-")
    assert len(name.rsplit("-", 1)[-1]) == 8


def test_branch_name_without_a_diff_stays_plain():
    assert branch_name("payments:1", None) == "patchthecode/payments:1"
