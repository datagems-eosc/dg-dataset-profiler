"""size and encodingFormat of the Dataset node (UI request of 27 Nov 2026, schema.org terms per moma-management#31)."""

import pytest

from dataset_profiler.profile_components.distribution import (
    content_size_bytes,
    dataset_file_totals,
)


def size(value):
    return {"@type": "sc:QuantitativeValue", "value": value, "unitCode": "AD"}


def file_object(file_id, encoding, size=None, contained_in=None):
    item = {"@type": "cr:FileObject", "@id": file_id, "encodingFormat": encoding, "contentSize": size or ""}
    if contained_in:
        item["containedIn"] = {"@id": contained_in}
    return item


@pytest.mark.parametrize("value, expected", [
    ("2010494 B", 2010494), (" 0 B ", 0), ("", None), (None, None), ("12 MB", None), ("12", None),
])
def test_content_size_parsing(value, expected):
    assert content_size_bytes(value) == expected


def test_sizes_are_summed_and_formats_are_distinct_and_sorted():
    totals = dataset_file_totals([
        {"@type": "cr:FileSet", "@id": "set", "contentSize": "300 B", "encodingFormat": "application/pdf"},
        file_object("a", "text/csv", "100 B"),
        file_object("b", "application/pdf", "120 B", contained_in="set"),
        file_object("c", "application/pdf", "180 B", contained_in="set"),
    ])
    # The file set is not added on top of the files inside it.
    assert totals == {"size": size(400), "encodingFormat": ["application/pdf", "text/csv"]}


def test_sheets_of_a_workbook_are_not_files():
    xls = "application/vnd.ms-excel"
    sheet = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    totals = dataset_file_totals([
        file_object("book", xls, "5000 B"),
        {"@type": "cr:FileObject", "@id": "s1", "name": "Sheet1", "containedIn": {"@id": "book"}, "encodingFormat": sheet},
    ])
    assert totals == {"size": size(5000), "encodingFormat": [xls]}


def test_database_tables_have_a_format_but_no_size():
    totals = dataset_file_totals([
        {"@type": "dg:DatabaseConnection", "@id": "db", "encodingFormat": "text/sql"},
        file_object("t1", "text/sql", contained_in="db"),
        file_object("t2", "text/sql", contained_in="db"),
    ])
    # No size at all, rather than a null one.
    assert totals == {"encodingFormat": ["text/sql"]}


def test_no_files():
    assert dataset_file_totals([]) == {"encodingFormat": []}


def test_an_empty_file_has_a_size():
    assert dataset_file_totals([file_object("a", "text/plain", "0 B")])["size"] == size(0)
