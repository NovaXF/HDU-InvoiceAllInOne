import json
import os
import shutil
import stat
import tempfile
import time
from pathlib import Path

from core.excel_writer import generate_stack_excel
from core.invoice_checks import duplicate_messages, missing_number_messages
from core.pdf_parser import extract_invoice_data
from core.stack_paths import folder_metadata, natural_key, stack_invoice_paths
from models.invoice import Batch, DateGroup, Invoice, OrderScreenshot, Stack


STATE_FILE = "invoices.json"


def _remove_tree(path: Path, *, ignore_errors: bool = False) -> None:
    def retry_readonly(operation, filename, exc_info):
        error = exc_info[1]
        if not isinstance(error, PermissionError):
            raise error
        # copy2 preserves the Windows read-only flag of invoice PDFs/images.
        os.chmod(filename, os.stat(filename).st_mode | stat.S_IWRITE)
        operation(filename)

    for attempt in range(3):
        try:
            if path.exists():
                shutil.rmtree(path, onerror=retry_readonly)
            return
        except OSError:
            if attempt == 2:
                if not ignore_errors:
                    raise
                return
            time.sleep(0.1 * (attempt + 1))


def _state_path_for_stack(stack_dir: Path) -> Path:
    return stack_dir / STATE_FILE


def _write_stack_state(batch: Batch, stack: Stack, stack_dir: Path | None = None) -> None:
    stack_dir = stack_dir or batch.output_dir / stack.folder_name(batch.date_str)
    stack_dir.mkdir(parents=True, exist_ok=True)
    invoice_ids = {invoice.invoice_id for invoice in stack.invoices}
    stack_batch = Batch(
        date_str=batch.date_str,
        output_dir=batch.output_dir,
        stacks=[stack],
        screenshots=[
            screenshot for screenshot in batch.screenshots
            if screenshot.matched_invoice_id in invoice_ids
        ],
        batch_version=batch.batch_version,
        stack_dir=stack_dir,
        active_stack_index=stack.index,
    )
    with open(_state_path_for_stack(stack_dir), "w", encoding="utf-8") as f:
        json.dump(stack_batch.to_dict(), f, ensure_ascii=False, indent=2)


def save_batch(batch: Batch) -> None:
    _validate_output_duplicates(batch, batch.stacks)
    for stack in batch.stacks:
        _write_stack_state(batch, stack)


def load_batch(path: Path, warnings: list[str] | None = None) -> Batch:
    stack_dir = path if path.is_dir() else path.parent
    json_path = path if path.is_file() else _state_path_for_stack(stack_dir)
    if not json_path.is_file():
        raise FileNotFoundError("未找到该叠目录内的 invoices.json。")
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    batch = Batch.from_dict(data)
    batch.stack_dir = stack_dir
    batch.output_dir = stack_dir.parent
    metadata = folder_metadata(stack_dir)
    active = next((s for s in batch.stacks if s.index == batch.active_stack_index), None)
    selected = [active] if active is not None else batch.stacks
    if metadata and len(selected) == 1:
        folder_date, folder_index = metadata
        stack = selected[0]
        if warnings is not None and (batch.date_str, stack.index) != metadata:
            warnings.append(f"目录与旧记录不一致，按目录载入：{stack_dir}；"
                            f"旧记录 {batch.date_str} 第{stack.index}叠；"
                            f"目录 {folder_date} 第{folder_index}叠（未修改原文件）")
        batch.date_str = folder_date
        stack.index = folder_index
        batch.stacks = [stack]
        batch.active_stack_index = folder_index
        for inv in stack.invoices:
            inv.stack_index = folder_index
        for shot in batch.screenshots:
            if shot.matched_invoice_id in {inv.invoice_id for inv in stack.invoices}:
                shot.matched_stack_index = folder_index
    for invoice in batch.all_invoices():
        local = next((path for path in stack_invoice_paths(stack_dir, invoice.filename) if path.is_file()), None)
        if local is not None:
            invoice.source_path = local
            invoice.output_path = local
            invoice.is_existing = True
        elif invoice.output_path and invoice.output_path.is_file():
            invoice.source_path = invoice.output_path
            invoice.is_existing = True
        if invoice.unique_key is None:
            try:
                invoice.invoice_number = extract_invoice_data(invoice.source_path).invoice_number
            except Exception as exc:
                if warnings is not None:
                    warnings.append(f"补读发票号码失败：{invoice.source_path}：{exc}")
            if warnings is not None:
                warnings.extend(missing_number_messages([(invoice, f"{stack_dir} / {invoice.filename}")]))
    for screenshot in batch.screenshots:
        local = stack_dir / "订单截图" / screenshot.filename
        if local.is_file():
            screenshot.source_path = local
            screenshot.output_path = local
        elif screenshot.output_path and screenshot.output_path.is_file():
            screenshot.source_path = screenshot.output_path
    return batch


def discover_state_files(parent_dir: Path) -> list[Path]:
    if not parent_dir.is_dir():
        raise FileNotFoundError("未找到可扫描的目录。")
    return sorted((path for path in parent_dir.rglob(STATE_FILE) if path.is_file()
                   and not any(part.startswith('.') for part in path.relative_to(parent_dir).parts[:-1])),
                  key=lambda path: natural_key(path.relative_to(parent_dir)))


def load_date_groups_from_parent(parent_dir: Path) -> tuple[list[DateGroup], list[str]]:
    state_files = discover_state_files(parent_dir)
    grouped: dict[str, DateGroup] = {}
    errors: list[str] = []
    seen_state_files: set[Path] = set()
    duplicate_entries = []

    for state_file in state_files:
        resolved_state_file = state_file.resolve()
        if resolved_state_file in seen_state_files:
            continue
        seen_state_files.add(resolved_state_file)
        try:
            batch = load_batch(state_file, errors)
        except Exception as exc:
            errors.append(f"{state_file}: {exc}")
            continue

        group = grouped.get(batch.date_str)
        if group is None:
            group = DateGroup(
                date_str=batch.date_str,
                output_dir=batch.output_dir,
                stacks=[],
                screenshots=[],
                source_state_files=[],
                locked=True,
                active_stack_index=batch.active_stack_index,
            )
            grouped[batch.date_str] = group

        existing_invoice_keys = {
            invoice.invoice_id
            for stack in group.stacks
            for invoice in stack.invoices
        }
        screenshot_ids = {screenshot.screenshot_id for screenshot in group.screenshots}
        invoice_id_to_new_stack_index: dict[str, int] = {}

        source_stacks = batch.stacks
        if batch.active_stack_index is not None:
            active_stack = next(
                (stack for stack in batch.stacks if stack.index == batch.active_stack_index),
                None,
            )
            if active_stack is not None:
                source_stacks = [active_stack]

        for stack in source_stacks:
            duplicate_entries.extend((invoice, f"{state_file.parent} / {invoice.filename}")
                                     for invoice in stack.invoices)
            unique_invoices = [invoice for invoice in stack.invoices if invoice.invoice_id not in existing_invoice_keys]
            if stack.invoices and not unique_invoices:
                continue
            new_index = stack.index
            if any(existing.index == new_index for existing in group.stacks):
                errors.append(f"叠号冲突，未合并：{state_file} / 第{new_index}叠；请核对目录，避免错配原文件夹。")
                continue
            stack.invoices = unique_invoices
            for invoice in stack.invoices:
                invoice.stack_index = new_index
                existing_invoice_keys.add(invoice.invoice_id)
                invoice_id_to_new_stack_index[invoice.invoice_id] = new_index
            group.stacks.append(stack)

        for screenshot in batch.screenshots:
            if screenshot.screenshot_id in screenshot_ids:
                continue
            if screenshot.matched_invoice_id not in invoice_id_to_new_stack_index:
                continue
            if screenshot.matched_invoice_id:
                screenshot.matched_stack_index = invoice_id_to_new_stack_index.get(
                    screenshot.matched_invoice_id,
                    screenshot.matched_stack_index,
                )
            group.screenshots.append(screenshot)
            screenshot_ids.add(screenshot.screenshot_id)

        group.source_state_files.append(state_file)
        if group.output_dir != batch.output_dir:
            group.output_dir = batch.output_dir
        if batch.active_stack_index is not None:
            group.active_stack_index = batch.active_stack_index if group.stacks else None

    for group in grouped.values():
        group.stacks.sort(key=lambda stack: stack.index)
    errors.extend(duplicate_messages(duplicate_entries))
    return sorted(grouped.values(), key=lambda item: natural_key(item.date_str)), errors


def _validate_output_duplicates(batch: Batch, selected: list[Stack]) -> None:
    entries = [(inv, f"{batch.date_str} 第{stack.index}叠 / {inv.filename}")
               for stack in batch.stacks for inv in stack.invoices]
    issues = missing_number_messages(entries) + duplicate_messages(entries)
    if issues:
        raise ValueError("发票检查未通过，未输出。请先处理票号缺失或重复发票：\n" + "\n".join(issues[:8]))
    # A new session must also check earlier output in the chosen directory.
    # The selected targets will be replaced, so their old snapshots are excluded.
    targets = {(batch.output_dir / stack.folder_name(batch.date_str)).resolve() for stack in selected}
    incoming = {inv.unique_key: f"{batch.date_str} 第{stack.index}叠 / {inv.filename}"
                for stack in selected for inv in stack.invoices if inv.unique_key is not None}
    if not incoming or not batch.output_dir.is_dir():
        return
    for state in discover_state_files(batch.output_dir):
        relative = state.relative_to(batch.output_dir)
        if state.parent.resolve() in targets or any(part.startswith('.') for part in relative.parts[:-1]):
            continue
        try:
            existing = load_batch(state)
            stacks = existing.stacks
            active = existing.active_stack_index
            if active is not None and any(s.index == active for s in stacks):
                stacks = [s for s in stacks if s.index == active]
            for stack in stacks:
                for invoice in stack.invoices:
                    issues.extend(missing_number_messages([(invoice, f"{state.parent} / {invoice.filename}")]))
                    number = invoice.unique_key
                    if number in incoming:
                        issues.append(f"重复发票号码：{number}\n已有位置：{state.parent}\n新增位置：{incoming[number]}")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"无法检查已有输出 {state}，未输出：{exc}") from exc
    if issues:
        raise ValueError("已有发票重复或票号缺失，无法完成查重，未输出：\n" + "\n".join(issues[:8]))


def _copy_source(source_path: Path, output_path: Path | None, destination: Path) -> None:
    source = source_path if source_path.is_file() else output_path
    if source is None or not source.is_file():
        raise FileNotFoundError(f"源文件不存在：{source_path}")
    shutil.copy2(source, destination)


def _prepare_stack(batch: Batch, stack: Stack, reimburser: str) -> tuple[Path, Path, dict]:
    target_dir = batch.output_dir / stack.folder_name(batch.date_str)
    temp_dir = Path(tempfile.mkdtemp(prefix=f".{target_dir.name}.tmp-", dir=batch.output_dir))
    invoice_dir = temp_dir / "发票"
    screenshot_dir = temp_dir / "订单截图"
    invoice_dir.mkdir()
    screenshot_dir.mkdir()
    screenshot_by_invoice_id = {
        screenshot.matched_invoice_id: screenshot
        for screenshot in batch.screenshots
        if screenshot.matched_invoice_id
    }
    stack_result = {
        "folder": str(target_dir),
        "date": batch.date_str,
        "stack_index": stack.index,
        "count": stack.count,
        "total": round(stack.total, 2),
        "screenshot_count": 0,
        "invoices": [],
        "screenshots": [],
    }
    try:
        for i, invoice in enumerate(stack.invoices, 1):
            amount_str = f"{invoice.amount:.2f}" if invoice.amount is not None else "未知"
            new_name = f"{i}、{amount_str}.pdf"
            dest = invoice_dir / new_name
            _copy_source(invoice.source_path, invoice.output_path, dest)
            invoice.stack_index = stack.index
            invoice.output_path = target_dir / "发票" / new_name
            invoice.display_name = new_name
            stack_result["invoices"].append({
                "index": i,
                "filename": new_name,
                "amount": invoice.amount,
                "source": str(invoice.source_path),
            })

            screenshot = screenshot_by_invoice_id.get(invoice.invoice_id)
            if screenshot is None:
                continue
            screenshot_name = f"{i}、{amount_str}{screenshot.source_path.suffix.lower()}"
            screenshot_dest = screenshot_dir / screenshot_name
            _copy_source(screenshot.source_path, screenshot.output_path, screenshot_dest)
            screenshot.matched_stack_index = stack.index
            screenshot.output_path = target_dir / "订单截图" / screenshot_name
            screenshot.display_name = screenshot_name
            stack_result["screenshot_count"] += 1
            stack_result["screenshots"].append({
                "index": i,
                "filename": screenshot_name,
                "amount": screenshot.amount,
                "source": str(screenshot.source_path),
            })

        generate_stack_excel(stack, batch.date_str, batch.output_dir, reimburser, stack_dir=temp_dir)
        _write_stack_state(batch, stack, temp_dir)
    except Exception:
        _remove_tree(temp_dir, ignore_errors=True)
        raise
    return temp_dir, target_dir, stack_result


def materialize_selected_stacks(
    batch: Batch,
    stack_indexes: set[int] | None = None,
    reimburser: str = "",
) -> list[dict]:
    selected = [stack for stack in batch.stacks if stack_indexes is None or stack.index in stack_indexes]
    _validate_output_duplicates(batch, selected)
    batch.output_dir.mkdir(parents=True, exist_ok=True)
    prepared: list[tuple[Path, Path, dict]] = []
    replaced: list[tuple[Path, Path | None]] = []
    try:
        # Prepare all selected stacks first so moving a file between existing
        # stacks cannot delete the source before the destination is ready.
        for stack in selected:
            prepared.append(_prepare_stack(batch, stack, reimburser))
        for temp_dir, target_dir, _ in prepared:
            backup_dir = None
            if target_dir.exists():
                backup_dir = Path(tempfile.mkdtemp(prefix=f".{target_dir.name}.backup-", dir=batch.output_dir))
                backup_dir.rmdir()
                target_dir.rename(backup_dir)
            try:
                temp_dir.rename(target_dir)
            except Exception:
                if backup_dir is not None and backup_dir.exists():
                    backup_dir.rename(target_dir)
                raise
            replaced.append((target_dir, backup_dir))
    except Exception:
        for target_dir, backup_dir in reversed(replaced):
            if target_dir.exists():
                _remove_tree(target_dir, ignore_errors=True)
            if backup_dir is not None and backup_dir.exists():
                backup_dir.rename(target_dir)
        for temp_dir, _, _ in prepared:
            if temp_dir.exists():
                _remove_tree(temp_dir, ignore_errors=True)
        raise

    # Replacement is committed. A cleanup failure must never roll back to
    # backups that may already have been partly or completely deleted.
    for (_, backup_dir), (_, _, result) in zip(replaced, prepared):
        if backup_dir is not None:
            try:
                _remove_tree(backup_dir)
            except OSError as exc:
                result["cleanup_warning"] = (
                    f"新内容已保存，但旧备份未能清理：{backup_dir}\n"
                    f"请关闭占用该目录的程序后删除此备份。原因：{exc}"
                )

    if batch.active_stack_index is not None:
        active = next((s for s in batch.stacks if s.index == batch.active_stack_index), None)
        if active is not None:
            batch.stack_dir = batch.output_dir / active.folder_name(batch.date_str)
    elif batch.stacks:
        batch.stack_dir = batch.output_dir / batch.stacks[0].folder_name(batch.date_str)
    return [result for _, _, result in prepared]


def materialize_batch(batch: Batch, reimburser: str = "") -> list[dict]:
    return materialize_selected_stacks(batch, reimburser=reimburser)


def create_new_batch(stacks: list[Stack], output_dir: Path, date_str: str, screenshots: list[OrderScreenshot] | None = None, reimburser: str = "") -> tuple[Batch, list[dict]]:
    if not stacks:
        raise ValueError("没有可生成的发票叠。")
    batch = Batch(
        date_str=date_str,
        output_dir=output_dir,
        stacks=stacks,
        screenshots=screenshots or [],
        stack_dir=output_dir / stacks[0].folder_name(date_str),
        active_stack_index=1,
    )
    results = materialize_batch(batch, reimburser)
    return batch, results
