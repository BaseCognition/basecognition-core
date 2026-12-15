from pathlib import Path

from basecognition.cli import init, scan

ADAPTER = """
class Pms:
    async def get_reservation(self, reservation_id):
        ...
    async def modify_reservation(self, reservation_id, changes):
        ...
    async def cancel_reservation(self, reservation_id, reason=None):
        ...
    async def apply_credit(self, folio_id, amount):
        ...
"""
DISPATCH = """
async def execute(fn, args):
    return await fn(**args)

async def on_webhook(event):
    if event == "call_ended":
        ...
"""


def test_init_pairs_writes_with_reads_and_writes_the_plan(tmp_path: Path) -> None:
    (tmp_path / "pms.py").write_text(ADAPTER)
    (tmp_path / "tools.py").write_text(DISPATCH)
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "ignored.py").write_text(ADAPTER)

    plan = scan(tmp_path)
    assert sorted((w.name, r.name) for w, r in plan.pairs) == [
        ("cancel_reservation", "get_reservation"),
        ("modify_reservation", "get_reservation"),
    ]
    assert [m.name for m in plan.unpaired] == ["apply_credit"]
    assert [(f, n) for f, n, _ in plan.dispatchers] == [("tools.py", 3)]
    assert plan.transcripts[0][0] == "tools.py"

    out = init(tmp_path, "front-desk")
    verifiers = (out / "verifiers.py").read_text()
    compile(verifiers, "verifiers.py", "exec")
    assert '@bc.verifier("modify_reservation")' in verifiers
    assert 'adapter.get().get_reservation(args["reservation_id"])' in verifiers
    assert "apply_credit" in (out / "plan.md").read_text()
    assert (tmp_path / ".claude/skills/basecognition-install/SKILL.md").exists()
