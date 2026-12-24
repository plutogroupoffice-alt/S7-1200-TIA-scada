"""Withdrawals are a filter of the party register, not a second page. Interactive coverage: frontend/test."""
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / 'frontend/src'


def test_withdrawals_and_party_statement_have_direct_navigation():
    app = (SRC/'App.tsx').read_text()
    assert 'workstation === "S7" && (' in app and '<PartiesHubView' in app
    assert 'workstation === "S8"' not in app and 'QuickQueryView' not in app
    assert app.count('<StatementBuilder') == 1
    src = (SRC/'components/hub/PartiesHubView.tsx').read_text()
    assert '/api/parties/customers/material-consumption' in src
    assert all(k in src for k in ('customer_id','material_id','date_from','date_to','material-statement'))
    # المسحوبات صارت تصفية داخل سجل الأطراف: حالة العرض + كشف الحساب المباشر
    assert 'const withdrawals = view === "withdrawals"' in src and 'openStatement' in src


def test_paper_and_workbook_use_the_same_chosen_statement():
    src = (SRC/'components/StatementBuilder.tsx').read_text()
    assert 'statementHtml(' in src and 'srcDoc={html}' in src and 'downloadSheet(' in src
    assert '/statement`' in (SRC/'partyStatement.ts').read_text()
