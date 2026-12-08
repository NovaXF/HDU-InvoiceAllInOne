import itertools
import json
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from core.finance import FinanceLedger, cents, matches, read_catalog, search_combinations, totals


def write_stack(root, person="HLT", day="2026年10月18日", index=1, amounts=(20, 35, 50), numbers=None):
    folder = root / person / f"{day}报销第{index}叠"
    folder.mkdir(parents=True, exist_ok=True)
    invoices = [{"invoice_id": f"{person}-{day}-{index}-{i}", "amount": value,
                 "invoice_number": numbers[i] if numbers else f"{person}-{index}-{i}",
                 "display_name": f"发票{i}.pdf", "remark": "张三" if i % 2 == 0 else "李四",
                 "item_names": ["摄像头采购", "零件"], "source": f"old/{i}.pdf"}
                for i, value in enumerate(amounts)]
    path = folder / "invoices.json"
    path.write_text(json.dumps({"date_str": day, "stacks": [{"stack_index": index, "invoices": invoices}]}), encoding="utf-8")
    return path


class FinanceCoreTests(unittest.TestCase):
    def test_renamed_duplicate_does_not_hide_first_stack_or_change_ledger_identity(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first = write_stack(root, person="HHY", day="2026年10月26日", index=1,
                                numbers=["001", "002", "003"])
            duplicate = first.parent.parent / "2026年10月26日报销第13叠" / "invoices.json"
            duplicate.parent.mkdir()
            data = json.loads(first.read_text(encoding="utf-8"))
            data["date_str"] = "2026年10月20日"
            data["active_stack_index"] = 2
            data["stacks"][0]["stack_index"] = 2
            duplicate.write_text(json.dumps(data), encoding="utf-8")
            original = duplicate.read_bytes()
            before, _ = read_catalog(duplicate.parent)
            self.assertEqual({inv.date for inv in before}, {"2026年10月26日"})
            self.assertTrue(all(inv.stack_name.startswith("第13叠") for inv in before))
            ledger = FinanceLedger(root)
            ledger.update([before[0].key], received="2026-11-08")
            records, warnings = read_catalog(root)
            self.assertEqual(len(records), 3)
            self.assertTrue(all(inv.state_path == first for inv in records))
            self.assertEqual(records[0].sources, [str(first), str(duplicate)])
            self.assertTrue(ledger.entry(records[0].key).get("received"))
            self.assertEqual(totals(records, ledger)["amount"], 10500)
            self.assertTrue(any("目录与旧记录不一致" in w for w in warnings))
            self.assertEqual(sum("重复发票" in w for w in warnings), 3)
            self.assertEqual(duplicate.read_bytes(), original)

    def test_catalog_orders_stacks_and_invoice_names_numerically(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for index in (13, 2, 10, 1, 12, 3):
                write_stack(root, index=index, amounts=[1])
            records, warnings = read_catalog(root)
            self.assertFalse(warnings)
            self.assertEqual([inv.stack_name.split(" · ")[0] for inv in records],
                             [f"第{i}叠" for i in (1, 2, 3, 10, 12, 13)])

    def test_money_exact_and_invalid(self):
        self.assertEqual(cents(0.1 + 0.2), 30)
        self.assertEqual(cents("12.345"), 1235)
        for value in (None, "NaN", "Infinity", "oops"):
            with self.assertRaises(ValueError):
                cents(value)

    def test_catalog_keeps_person_and_original_stack(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            write_stack(root, index=3)
            write_stack(root, person="WZK", index=3)
            invoices, warnings = read_catalog(root)
            self.assertFalse(warnings)
            self.assertEqual(len(invoices), 6)
            self.assertEqual({inv.owner for inv in invoices}, {"HLT", "WZK"})
            self.assertEqual(len({inv.stack_key for inv in invoices}), 2)
            self.assertTrue(all(inv.stack_name.startswith("第3叠") for inv in invoices))
            person_invoices, _ = read_catalog(root / "HLT")
            self.assertTrue(all(inv.owner == "HLT" for inv in person_invoices))
            stack_invoices, _ = read_catalog(next((root / "HLT").iterdir()))
            self.assertTrue(all(inv.owner == "HLT" for inv in stack_invoices))

    def test_duplicate_identity_not_equal_amount_and_bad_file(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            write_stack(root, numbers=["001", "002", "003"], amounts=[50, 50, None])
            write_stack(root, person="WZK", numbers=["001", "004", "005"], amounts=[99, 50, 10])
            bad = root / "bad" / "invoices.json"
            bad.parent.mkdir()
            bad.write_text("bad", encoding="utf-8")
            invoices, warnings = read_catalog(root)
            self.assertEqual(len(invoices), 5)
            self.assertEqual(sum(inv.amount == 5000 for inv in invoices), 3)
            self.assertTrue(any("信息冲突" in warning for warning in warnings))
            self.assertTrue(any("无法完整读取" in warning for warning in warnings))
            self.assertEqual(len(next(inv for inv in invoices if inv.number == "001").sources), 2)

    def test_ledger_persists_undo_and_never_writes_sources(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = write_stack(root)
            original = source.read_bytes()
            invoices, _ = read_catalog(root)
            ledger = FinanceLedger(root)
            keys = [inv.key for inv in invoices]
            ledger.update(keys, add_tags={"智能视觉组"}, received="2026-11-07")
            ledger.update([keys[0]], add_tags={"比赛采购"}, special=True, note="补材料")
            ledger = FinanceLedger(root)
            self.assertEqual(set(ledger.entry(keys[0])["tags"]), {"智能视觉组", "比赛采购"})
            ledger.update([keys[0]], received=None)
            ledger.undo()
            self.assertEqual(ledger.entry(keys[0])["received"], "2026-11-07")
            self.assertEqual(source.read_bytes(), original)

    def test_failed_save_does_not_apply_or_undo(self):
        with TemporaryDirectory() as directory:
            ledger = FinanceLedger(Path(directory))
            with patch("core.finance.write_json_atomic", side_effect=OSError("read only")):
                with self.assertRaises(OSError):
                    ledger.update(["key"], special=True)
            self.assertEqual(ledger.entry("key"), {})
            self.assertFalse(ledger.undo_stack)

    def test_status_totals_and_filtering(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            write_stack(root, amounts=[20, 35, 50])
            invoices, _ = read_catalog(root)
            ledger = FinanceLedger(root)
            ledger.update([invoices[0].key], received="2026-11-07", special=True, note="待补材料", add_tags={"视觉组"})
            ledger.update([invoices[1].key], returned="2026-11-06")  # advance before school payment
            stats = totals(invoices + invoices[:1], ledger)
            self.assertEqual((stats["count"], stats["amount"], stats["outstanding"]), (3, 10500, 2000))
            self.assertEqual((stats["unreceived"], stats["unreturned"]), (8500, 7000))
            self.assertTrue(matches(invoices[0], ledger, "摄像头 材料", special=True, received="yes", tag="视觉组"))
            self.assertFalse(matches(invoices[1], ledger, reimburser="张三"))
            self.assertTrue(matches(invoices[0], ledger, keyword=invoices[0].number[-3:]))
            self.assertFalse(matches(invoices[0], ledger, keyword="视觉组待补材料"))

    def test_corrupt_ledger_refuses_overwrite(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".invoice-finance.json").write_text('{"version":999,"invoices":{}}', encoding="utf-8")
            with self.assertRaises(ValueError):
                FinanceLedger(root)

    def test_other_window_changes_are_not_overwritten(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = FinanceLedger(root), FinanceLedger(root)
            first.update(["a"], special=True)
            with self.assertRaises(ValueError):
                second.update(["b"], special=True)
            self.assertTrue(FinanceLedger(root).entry("a")["special"])
            self.assertFalse(FinanceLedger(root).entry("b"))

    def test_multi_tag_union_and_rename(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            write_stack(root)
            invoices, _ = read_catalog(root)
            ledger = FinanceLedger(root)
            ledger.update([invoices[0].key], add_tags={"A", "B"})
            ledger.update([invoices[1].key], add_tags={"B"})
            found = [inv for inv in invoices if matches(inv, ledger, tag=("A", "B"))]
            self.assertEqual(totals(found, ledger)["amount"], 5500)
            ledger.update([inv.key for inv in invoices], rename_tag=("B", "C"))
            self.assertEqual(ledger.entry(invoices[0].key)["tags"], ["A", "C"])
            ledger.undo()
            self.assertEqual(ledger.entry(invoices[0].key)["tags"], ["A", "B"])


class CombinationTests(unittest.TestCase):
    def test_exact_multiple_solutions_and_equal_amount_identities(self):
        result = search_combinations([("a", 2000), ("b", 3500), ("c", 5000), ("d", 5000)], 8500)
        self.assertTrue(result.complete)
        self.assertEqual({frozenset(row) for row in result.combinations}, {frozenset(("b", "c")), frozenset(("b", "d"))})

    def test_no_reuse_and_no_solution(self):
        self.assertEqual(search_combinations([("a", 50)], 100).combinations, [])
        self.assertTrue(search_combinations([("a", 50)], 101).complete)

    def test_twenty_invoice_solution(self):
        values = [(str(i), 10001 + i) for i in range(20)]
        result = search_combinations(values, sum(value for _, value in values))
        self.assertTrue(result.complete)
        self.assertEqual(set(result.combinations[0]), {key for key, _ in values})

    def test_against_exhaustive_random_inputs(self):
        generator = random.Random(72)
        for _ in range(30):
            values = [(str(i), generator.randint(1, 40)) for i in range(9)]
            target = generator.randint(1, 150)
            expected = {frozenset(key for key, _ in combination)
                        for count in range(1, 10)
                        for combination in itertools.combinations(values, count)
                        if sum(amount for _, amount in combination) == target}
            result = search_combinations(values, target, limit=1000)
            self.assertTrue(result.complete)
            self.assertEqual({frozenset(row) for row in result.combinations}, expected)

    def test_resource_limits_cancel_and_invalid_inputs(self):
        values = [(str(i), 1) for i in range(30)]
        limited = search_combinations(values, 15, limit=3)
        self.assertFalse(limited.complete)
        self.assertEqual(len(limited.combinations), 3)
        self.assertFalse(search_combinations(values, 15, cancelled=lambda: True).complete)
        self.assertFalse(search_combinations(values, 15, max_nodes=1).complete)
        self.assertFalse(search_combinations(values, 15, max_seconds=0).complete)
        for candidates, target in (([("x", 0)], 50), ([("x", -5)], 50), ([("x", 50), ("x", 10)], 50), ([], 0)):
            with self.assertRaises(ValueError):
                search_combinations(candidates, target)

    def test_large_target_fallback(self):
        result = search_combinations([("a", 20_000_003), ("b", 30_000_007), ("c", 40_000_011)], 50_000_010)
        self.assertTrue(result.complete)
        self.assertEqual(set(result.combinations[0]), {"a", "b"})


if __name__ == "__main__":
    unittest.main()
