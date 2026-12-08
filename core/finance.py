"""Local finance ledger. Source invoice files are always read-only."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
from math import gcd
from pathlib import Path
import re
import time
import unicodedata

from core.app_paths import write_json_atomic
from core.stack_paths import folder_metadata, natural_key, stack_invoice_paths


LEDGER_FILE = ".invoice-finance.json"


def cents(value) -> int:
    try:
        number = Decimal(str(value))
        if not number.is_finite():
            raise ValueError("金额必须为有限数字")
        return int((number * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"无效金额：{value}") from exc


def money(value: int) -> str:
    return f"{Decimal(value) / 100:,.2f}"


def normalized(value) -> str:
    return "".join(unicodedata.normalize("NFKC", str(value or "")).split()).casefold()


def search_amount(keyword: str) -> int | None:
    query = unicodedata.normalize("NFKC", keyword).strip()
    amount = re.fullmatch(r"(?:¥\s*)?([+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]{1,2})?)\s*元?", query)
    if amount:
        try:
            return cents(amount[1].replace(",", ""))
        except ValueError:
            return None
    return None


def catalog_order(inv: FinanceInvoice, owner=None):
    return (natural_key(inv.owner if owner is None else owner), natural_key(inv.date),
            natural_key(inv.stack_name), natural_key(inv.name), natural_key(inv.stack_key))


@dataclass
class FinanceInvoice:
    key: str
    owner: str
    date: str
    stack_key: str
    stack_name: str
    state_path: Path
    name: str
    number: str
    code: str
    projects: str
    reimburser: str
    amount: int | None
    sources: list[str] = field(default_factory=list)
    file_paths: list[Path] = field(default_factory=list)

    def find_file(self) -> Path | None:
        return next((path for path in self.file_paths if path.is_file()), None)


def read_catalog(root: Path, cancelled=lambda: False) -> tuple[list[FinanceInvoice], list[str]]:
    """Keep source stack identity instead of using the editor's date merging."""
    root = root.resolve()
    records: dict[str, FinanceInvoice] = {}
    warnings = []
    for state in sorted(root.rglob("invoices.json"), key=lambda p: natural_key(p.relative_to(root))):
        if cancelled():
            break
        if not state.is_file():
            continue
        try:
            data = json.loads(state.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict) or not isinstance(data.get("stacks"), list):
                raise ValueError("缺少 stacks 列表")
            relative = state.relative_to(root)
            # A root/person/stack or root/stack layout; a directly selected stack
            # gets its parent name. Users can override uncertain owners in the ledger.
            owner = relative.parts[0] if len(relative.parts) >= 3 else (
                root.name if len(relative.parts) == 2 else root.parent.name)
            active = data.get("active_stack_index")
            stacks = data["stacks"]
            if active is not None and any(s.get("stack_index") == active for s in stacks):
                stacks = [s for s in stacks if s.get("stack_index") == active]
            metadata = folder_metadata(state.parent)
            date_str = str(data.get("date_str") or "未知日期")
            # A single-stack snapshot may retain stale values after its directory
            # is renamed. Never mutate it; use the explicit directory identity.
            if metadata and len(stacks) == 1:
                folder_date, folder_index = metadata
                old_index = stacks[0].get("stack_index", 1)
                if (date_str, old_index) != (folder_date, folder_index):
                    warnings.append(f"目录与旧记录不一致，按目录显示：{relative}；"
                                    f"旧记录 {date_str} 第{old_index}叠；"
                                    f"目录 {folder_date} 第{folder_index}叠（未修改原文件）")
                date_str = folder_date
            for stack_pos, stack in enumerate(stacks):
                index = metadata[1] if metadata and len(stacks) == 1 else stack.get("stack_index", stack_pos + 1)
                stack_key = f"{relative.as_posix()}#{index}"
                for position, inv in enumerate(stack.get("invoices", [])):
                    number = str(inv.get("invoice_number") or "")
                    identity = "number:" + normalized(number) if normalized(number) else (
                        "id:" + str(inv["invoice_id"]) if inv.get("invoice_id") else
                        f"source:{relative.as_posix()}#{index}#{position}")
                    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
                    try:
                        amount = cents(inv["amount"])
                    except (ValueError, KeyError):
                        amount = None
                        warnings.append(f"金额缺失或无效：{relative} / {number or position + 1}")
                    projects = inv.get("item_names") or []
                    if not isinstance(projects, list):
                        projects = [projects]
                    name = str(inv.get("display_name") or Path(inv.get("source") or "未知发票").name)
                    file_paths = list(stack_invoice_paths(state.parent, Path(name).name))
                    for field_name in ("output_path", "source"):
                        saved_path = inv.get(field_name)
                        if isinstance(saved_path, str) and saved_path:
                            file_paths.append(state.parent / saved_path)
                    record = FinanceInvoice(
                        key, owner, date_str, stack_key,
                        f"第{index}叠 · {state.parent.name}", state,
                        name,
                        number, str(inv.get("invoice_code") or ""),
                        "、".join(str(p) for p in projects), str(inv.get("remark") or ""), amount,
                        [str(state)], file_paths,
                    )
                    if key in records:
                        old = records[key]
                        old.sources.append(str(state))
                        old.file_paths.extend(file_paths)
                        conflict = (old.amount, old.reimburser, old.projects, old.owner) != (
                            amount, record.reimburser, record.projects, record.owner)
                        warnings.append(f"重复发票{'且信息冲突' if conflict else ''}，只统计首次记录："
                                        f"{number or identity}；{old.state_path}；{state}")
                    else:
                        records[key] = record
                    if not normalized(number) and not inv.get("invoice_id"):
                        warnings.append(f"发票缺少号码与 ID，移动目录后需核对：{relative} / {position + 1}")
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            warnings.append(f"无法完整读取 {state}：{exc}")
    return sorted(records.values(), key=catalog_order), warnings


class FinanceLedger:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.path = self.root / LEDGER_FILE
        self.data = {"version": 1, "invoices": {}}
        self.undo_stack: list[dict] = []
        self._fingerprint = None
        if self.path.exists():
            content = self.path.read_bytes()
            self._fingerprint = hashlib.sha256(content).hexdigest()
            loaded = json.loads(content.decode("utf-8"))
            if not isinstance(loaded, dict) or loaded.get("version") != 1 or not isinstance(loaded.get("invoices"), dict):
                raise ValueError("财务记录格式不受支持，请核对文件，避免覆盖")
            for entry in loaded["invoices"].values():
                if not isinstance(entry, dict) or not isinstance(entry.get("tags", []), list) or not all(
                    isinstance(tag, str) for tag in entry.get("tags", [])
                ):
                    raise ValueError("财务记录包含无效标签或条目，未覆盖原文件")
                for status in ("received", "returned"):
                    if entry.get(status):
                        date.fromisoformat(entry[status])
                if any(entry.get(name) is not None and not isinstance(entry[name], str) for name in ("owner", "note")):
                    raise ValueError("财务记录包含无效负责人或备注，未覆盖原文件")
                if "special" in entry and not isinstance(entry["special"], bool):
                    raise ValueError("财务记录包含无效待处理状态，未覆盖原文件")
            self.data = loaded

    def entry(self, key: str) -> dict:
        return self.data["invoices"].get(key, {})

    def owner(self, inv: FinanceInvoice) -> str:
        return self.entry(inv.key).get("owner") or inv.owner

    def update(self, keys, **changes):
        keys = set(keys)
        if not keys:
            return
        previous = deepcopy(self.data)
        updated = deepcopy(self.data)
        for key in keys:
            entry = updated["invoices"].setdefault(key, {})
            for field_name, value in changes.items():
                if field_name == "add_tags":
                    entry["tags"] = sorted(set(entry.get("tags", [])) | set(value))
                elif field_name == "remove_tags":
                    entry["tags"] = sorted(set(entry.get("tags", [])) - set(value))
                elif field_name == "rename_tag":
                    old, new = value
                    entry["tags"] = sorted({new if tag == old else tag for tag in entry.get("tags", [])})
                else:
                    entry[field_name] = value
        self._persist(updated)
        self.undo_stack.append(previous)
        self.undo_stack = self.undo_stack[-30:]
        self.data = updated

    def undo(self):
        if self.undo_stack:
            previous = self.undo_stack[-1]
            self._persist(previous)
            self.data = self.undo_stack.pop()

    def _persist(self, updated):
        current = hashlib.sha256(self.path.read_bytes()).hexdigest() if self.path.exists() else None
        if current != self._fingerprint:
            raise ValueError("财务记录已被其他窗口或程序修改，请先刷新后再操作，避免覆盖他人的记账")
        write_json_atomic(self.path, updated)
        self._fingerprint = hashlib.sha256(self.path.read_bytes()).hexdigest()


def totals(invoices: list[FinanceInvoice], ledger: FinanceLedger) -> dict:
    result = dict(count=0, amount=0, received=0, returned=0, outstanding=0,
                  unreceived=0, unreturned=0, special=0, unknown=0, stacks=0)
    seen = set()
    stacks = set()
    for inv in invoices:
        if inv.key in seen:
            continue
        seen.add(inv.key)
        stacks.add(inv.stack_key)
        entry = ledger.entry(inv.key)
        result["count"] += 1
        result["special"] += bool(entry.get("special"))
        if inv.amount is None:
            result["unknown"] += 1
            continue
        result["amount"] += inv.amount
        result["received" if entry.get("received") else "unreceived"] += inv.amount
        result["returned" if entry.get("returned") else "unreturned"] += inv.amount
        if entry.get("received") and not entry.get("returned"):
            result["outstanding"] += inv.amount
    result["stacks"] = len(stacks)
    return result


def matches(inv: FinanceInvoice, ledger: FinanceLedger, keyword="", owner="", reimburser="",
            date_value="", stack="", tag="", received="", returned="", special=False,
            *, search_field="auto") -> bool:
    entry = ledger.entry(inv.key)
    if owner and ledger.owner(inv) != owner:
        return False
    if reimburser and (inv.reimburser or "未填写") != reimburser:
        return False
    if date_value and inv.date != date_value:
        return False
    if stack and inv.stack_key != stack:
        return False
    wanted_tags = ({tag} if isinstance(tag, str) else set(tag)) if tag else set()
    if wanted_tags and not wanted_tags.intersection(entry.get("tags", [])):
        return False
    for field_name, value in (("received", received), ("returned", returned)):
        if value and bool(entry.get(field_name)) != (value == "yes"):
            return False
    if special and not entry.get("special"):
        return False
    words = keyword.split()
    if not words:
        return True
    if search_field in ("auto", "amount"):
        amount = search_amount(keyword)
        if amount is not None:
            return inv.amount == amount
        if search_field == "amount":
            return False
    if search_field == "auto":
        prefix, separator, invoice_number = unicodedata.normalize("NFKC", keyword).partition(":")
        if separator and prefix.strip() in ("发票号", "发票号码"):
            number = normalized(invoice_number)
            return bool(number) and number in normalized(inv.number)
    fields = {"filename": inv.name, "note": entry.get("note"), "number": inv.number}
    if search_field in fields:
        searchable = [normalized(fields[search_field])]
    else:
        searchable = [normalized(value) for value in (
            *fields.values(), inv.code, inv.projects, inv.reimburser, ledger.owner(inv),
            inv.date, inv.stack_name, *entry.get("tags", []))]
    return all(any(normalized_word in value for value in searchable)
               for normalized_word in map(normalized, words))


@dataclass
class CombinationResult:
    combinations: list[list[str]]
    complete: bool
    reason: str
    visited: int


def search_combinations(candidates: list[tuple[str, int]], target: int, cancelled=lambda: False,
                        limit=50, max_seconds=10.0, max_nodes=1_000_000) -> CombinationResult:
    """Enumerate distinct identities using suffix bitset feasibility and bounded DFS.

    Negative/zero candidates are rejected rather than silently changing the search.
    Bounded searches never claim uniqueness or no solution unless exhausted.
    """
    if target <= 0 or limit < 1:
        raise ValueError("目标金额及结果上限必须大于零")
    if len({key for key, _ in candidates}) != len(candidates):
        raise ValueError("候选存在重复身份")
    if any(amount <= 0 for _, amount in candidates):
        raise ValueError("组合搜索仅支持正金额，请排除零金额和负金额发票")
    start = time.monotonic()
    values = sorted(((key, amount) for key, amount in candidates if amount <= target),
                    key=lambda item: item[1], reverse=True)
    n = len(values)
    suffix_sum = [0] * (n + 1)
    suffix_gcd = [0] * (n + 1)
    divisor = 0
    for _, amount in values:
        divisor = gcd(divisor, amount)
    if divisor and target % divisor:
        return CombinationResult([], True, "搜索完成", 0)
    if divisor:
        target //= divisor
        values = [(key, amount // divisor) for key, amount in values]
    # At most ~24 MiB of suffix bits; large targets fall back to sum/gcd pruning.
    use_bits = target <= 2_000_000 and (n + 1) * (target + 1) <= 192_000_000
    bits = [1] * (n + 1) if use_bits else None
    mask = (1 << (target + 1)) - 1 if use_bits else 0
    for i in range(n - 1, -1, -1):
        if cancelled():
            return CombinationResult([], False, "已取消", 0)
        if time.monotonic() - start > max_seconds:
            return CombinationResult([], False, "达到计算时间上限", 0)
        amount = values[i][1]
        suffix_sum[i] = suffix_sum[i + 1] + amount
        suffix_gcd[i] = gcd(suffix_gcd[i + 1], amount)
        if bits is not None:
            bits[i] = (bits[i + 1] | (bits[i + 1] << amount)) & mask
    found = []
    visited = 0
    pending = [(0, target, ())]
    while pending:
        if cancelled():
            return CombinationResult(found, False, "已取消", visited)
        if visited >= max_nodes or time.monotonic() - start > max_seconds:
            return CombinationResult(found, False, "达到计算资源上限", visited)
        i, remaining, chosen = pending.pop()
        visited += 1
        if remaining == 0:
            found.append(list(chosen))
            if len(found) >= limit:
                return CombinationResult(found, False, f"达到 {limit} 组展示上限，结果可能未列全", visited)
            continue
        if i == n or remaining > suffix_sum[i] or remaining % suffix_gcd[i]:
            continue
        if bits is not None and not ((bits[i] >> remaining) & 1):
            continue
        key, amount = values[i]
        pending.append((i + 1, remaining, chosen))
        if amount <= remaining:
            pending.append((i + 1, remaining - amount, chosen + (key,)))
    return CombinationResult(found, True, "搜索完成", visited)
