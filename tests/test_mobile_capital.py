"""The phone's capital account (2026-12-09). ASCII only.

tests/capital_probe.js boots the whole app (mobile/app.js) in a node vm with a
stub DOM and a small in-memory IndexedDB and checks, with invented numbers:
movement validation; net / equity / available / per-slot / risk-budget
arithmetic; that sizePosition is identical to the old fixed-capital sizing when
there is no realised P&L and follows the equity when there is; the migration of
an existing sizing capital into one initial movement (idempotent); first-time
set, add, reduce, delete and a reload; export / import round trip including an
old-format backup with no movements; and the new overview, performance and
"more" pages. This module runs it (skipped when node is not installed) and adds
the source-level guards that need no node.

    python -m unittest tests.test_mobile_capital -v
"""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROBE = ROOT / "tests" / "capital_probe.js"
APP = (ROOT / "mobile" / "app.js").read_text(encoding="utf-8")
NODE = shutil.which("node")


def fn_body(name):
    i = APP.index("function %s(" % name)
    j = APP.index("\n}\n", i)
    return APP[i:j]


@unittest.skipUnless(NODE, "node is not installed")
class CapitalProbe(unittest.TestCase):
    def test_the_capital_account_behaves(self):
        proc = subprocess.run([NODE, str(PROBE)], cwd=str(ROOT), capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=180)
        out = (proc.stdout or "") + (proc.stderr or "")
        self.assertEqual(proc.returncode, 0, out[-3000:])
        self.assertRegex(out, r"PASS \d+")
        self.assertGreaterEqual(int(re.search(r"PASS (\d+)", out).group(1)), 100, out[-500:])


class CapitalSourceGuards(unittest.TestCase):
    def test_the_capital_row_is_a_meta_row_so_the_backup_carries_it(self):
        self.assertIn('const CAPITAL_META = "capital";', APP)
        self.assertIn("metaSet(CAPITAL_META, movementsToMeta(list))", fn_body("saveCapital"))
        exp = fn_body("exportBackup")
        # no special case: every non-private meta row is exported, so 'capital' is
        self.assertIn("PRIVATE_META.has(m.key)", exp)
        self.assertNotIn("capital", exp)
        # and the capital row is not private
        i = APP.index("const PRIVATE_META = new Set(")
        self.assertNotIn("CAPITAL", APP[i:APP.index(");", i)])

    def test_import_validates_the_movements_before_writing(self):
        imp = fn_body("runImport")
        self.assertIn("movementsFromMeta(capRow.value)", imp)
        self.assertIn("importedCap.dropped", imp)
        self.assertLess(imp.index("importedCap.dropped"), imp.index("dbPutMany"))
        self.assertIn("await ensureCapital()", imp)

    def test_boot_migrates_the_sizing_capital_once(self):
        boot = fn_body("boot")
        self.assertIn("await ensureCapital()", boot)
        body = fn_body("ensureCapital")
        self.assertIn("list.length", body)            # only when there are no movements
        self.assertIn("note: \"", body)

    def test_the_stores_and_db_version_are_untouched(self):
        self.assertIn("const DB_VERSION = 1;", APP)
        for store in ("positions", "executions", "marks", "meta"):
            self.assertIn('createObjectStore("%s"' % store, APP)
        self.assertNotIn("deleteObjectStore", APP)

    def test_sizing_base_is_the_equity_and_keeps_the_caption(self):
        self.assertIn("capital_cents: Math.max(acc.equityCents, 0)", fn_body("sizingFor"))
        self.assertIn('const SIZING_CAPTION = "', APP)
        i = APP.index("const SIZING_CAPTION")
        self.assertIn("依你設定的資金與風險自動換算，非投資建議", APP[i:i + 80])

    def test_the_last_tab_is_more(self):
        self.assertIn('["research", "更多"]', APP)
        self.assertNotIn('"研究"]', APP)

    def test_the_shell_version_moved(self):
        sw = (ROOT / "mobile" / "sw.js").read_text(encoding="utf-8")
        self.assertGreaterEqual(int(re.search(r'const VERSION = "v(\d+)"', sw).group(1)), 36)


if __name__ == "__main__":
    unittest.main()
