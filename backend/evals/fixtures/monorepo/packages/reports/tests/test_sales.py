from reports.sales import summary


def test_summary():
    assert summary([{"amount": 10}, {"amount": 5.5}]) == {"count": 2, "gross": 15.5}
