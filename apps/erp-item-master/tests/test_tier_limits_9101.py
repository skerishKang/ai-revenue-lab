"""#9101: the administrator row has no item-master bound of ours; a member keeps today's.

Each test builds its own input and ends on a fixed assertion; none imports another test.
"""

from __future__ import annotations

import pytest
from openpyxl import Workbook
from padiem_ai_core.tier_limits import MEMBER_LIMITS, limits_for_admin

from app.contracts import ItemMasterError, ItemRecord
from app.duplicate_detection import fuzzy_blocking_note, scan_duplicates
from app.extraction import normalize_extracted_fields
from app.normalization import normalize_code, normalize_text, parse_price, source_field
from app.pipeline import build_record
from app.source_reader import read_source
from app.template_binding import TemplateBindingError, bind_template

ADMIN = limits_for_admin(True)
MEMBER = limits_for_admin(False)


def test_a_member_and_an_unknown_grade_keep_every_item_master_value() -> None:
    expected = (500, 64, 40, 50_000, 64, 12, 400)
    for row in (MEMBER, limits_for_admin(None), MEMBER_LIMITS):
        assert (
            row.item_master_text_chars,
            row.item_master_code_chars,
            row.item_master_price_chars,
            row.item_master_source_rows,
            row.item_master_source_columns,
            row.item_master_header_search_rows,
            row.item_master_duplicate_block_size,
        ) == expected


def test_free_text_is_cut_for_a_member_and_whole_for_the_administrator() -> None:
    text = "가" * 100_000
    assert len(normalize_text(text)) == 500
    assert len(normalize_text(text, limits=MEMBER)) == 500
    assert len(normalize_text(text, limits=ADMIN)) == 100_000


def test_an_item_code_is_cut_for_a_member_and_whole_for_the_administrator() -> None:
    code = "ab" * 500
    assert normalize_code(code, limits=MEMBER) == code.upper()[:64]
    assert normalize_code(code, limits=ADMIN) == code.upper()


def test_a_long_price_is_refused_for_a_member_and_parsed_for_the_administrator() -> None:
    digits = "1" * 200
    assert parse_price(digits, limits=MEMBER) == (None, "price_too_long")
    assert parse_price(digits) == (None, "price_too_long")
    assert parse_price(digits, limits=ADMIN) == (digits, None)


def test_a_record_carries_the_grade_row_through_text_code_and_price() -> None:
    cells = {"item_code": "x" * 100, "item_name": "가" * 600, "purchase_price": "1" * 100}
    member = build_record(2, cells, locator="t:row2", limits=MEMBER)
    admin = build_record(2, cells, locator="t:row2", limits=ADMIN)
    assert (len(member.text("item_code")), len(member.text("item_name"))) == (64, 500)
    assert member.text("purchase_price") == ""
    assert (len(admin.text("item_code")), len(admin.text("item_name"))) == (100, 600)
    assert admin.text("purchase_price") == "1" * 100


def test_an_extracted_value_keeps_its_length_only_for_the_administrator() -> None:
    payload = {"fields": {"item_name": {"value": "가" * 600, "confidence": 1}}}
    member, member_errors = normalize_extracted_fields(payload, row_number=2)
    admin, admin_errors = normalize_extracted_fields(payload, row_number=2, limits=ADMIN)
    assert member_errors == () and admin_errors == ()
    assert len(member["item_name"].value) == 500
    assert len(admin["item_name"].value) == 600


def _write_rows(path, rows: int) -> None:
    lines = ["품목코드,상품명"] + [f"C{i},품목{i}" for i in range(rows)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")


def test_a_csv_is_read_to_50000_rows_for_a_member_and_to_the_end_for_the_administrator(tmp_path) -> None:
    source = tmp_path / "big.csv"
    _write_rows(source, 50_001)
    assert len(read_source(source).rows) == 50_000
    assert len(read_source(source, limits=MEMBER).rows) == 50_000
    assert len(read_source(source, limits=ADMIN).rows) == 50_001


def test_a_wide_csv_is_refused_for_a_member_and_read_for_the_administrator(tmp_path) -> None:
    source = tmp_path / "wide.csv"
    headers = ["품목코드", "상품명"] + [f"extra{i}" for i in range(63)]
    source.write_text(",".join(headers) + "\n" + ",".join(["C1", "볼트"] + [""] * 63) + "\n", encoding="utf-8-sig")
    assert len(headers) == 65
    with pytest.raises(ItemMasterError) as refused:
        read_source(source)
    assert refused.value.code == "too_many_columns"
    assert len(read_source(source, limits=ADMIN).rows) == 1


def _template_with_header_at(path, header_row: int):
    workbook = Workbook()
    sheet = workbook.active
    for index in range(header_row):
        sheet.append([f"안내 {index + 1}", "", ""])
    sheet.append(["품목코드", "품목명", "규격"])
    sheet.append(["BRG-1", "볼 베어링", "6205"])
    workbook.save(path)
    workbook.close()
    return path


def test_a_header_below_row_12_is_found_only_for_the_administrator(tmp_path) -> None:
    template = _template_with_header_at(tmp_path / "late.xlsx", 14)
    with pytest.raises(TemplateBindingError) as refused:
        bind_template(template)
    assert refused.value.code == "template_header_not_found"
    assert bind_template(template, limits=ADMIN).header_row_index == 14


def _same_prefix_records(count: int) -> list[ItemRecord]:
    return [
        ItemRecord(
            source_row=index + 2,
            fields={
                "item_name": source_field(f"ABCD{index:04d}", locator=f"t:row{index + 2}:item_name"),
                "unit": source_field("EA", locator=f"t:row{index + 2}:unit"),
            },
        )
        for index in range(count)
    ]


def test_a_block_of_400_is_compared_and_one_of_401_is_skipped_for_a_member() -> None:
    at_bound = scan_duplicates(_same_prefix_records(400), limits=MEMBER)
    assert (at_bound.skipped_blocks, at_bound.compared_pairs) == (0, 400 * 399 // 2)
    over = scan_duplicates(_same_prefix_records(401), limits=MEMBER)
    assert (over.skipped_blocks, over.compared_pairs) == (1, 0)
    assert scan_duplicates(_same_prefix_records(401)).skipped_blocks == 1


def test_a_block_of_401_is_compared_whole_for_the_administrator() -> None:
    scan = scan_duplicates(_same_prefix_records(401), limits=ADMIN)
    assert (scan.skipped_blocks, scan.compared_pairs) == (0, 401 * 400 // 2)


def test_the_report_names_the_block_bound_of_the_row_it_ran_with() -> None:
    assert "MAX_BLOCK_SIZE=400;" in fuzzy_blocking_note()
    assert "MAX_BLOCK_SIZE=400;" in fuzzy_blocking_note(MEMBER)
    assert "MAX_BLOCK_SIZE=none;" in fuzzy_blocking_note(ADMIN)
