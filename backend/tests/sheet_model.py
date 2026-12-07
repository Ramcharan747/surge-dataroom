"""A made-up operating model as a sheet layout (what sheetlayout.py writes), for the sheet tests.
About 320 rows by 15 columns: section headings on a dark fill, input rows in blue on yellow, bold
totals, italic growth rows, a monospaced row. Different seeds give the same labels and layout with
different numbers: the hard case for telling workbooks apart."""
from __future__ import annotations

import numpy as np


def model_layout(seed: int = 7, n_rows: int = 320, name: str = "Model") -> dict:
    g = np.random.default_rng(seed)
    cols = [244.0, 60.0] + [86.0] * 12 + [98.0]
    styles, index = [], {}

    def style(font="Arial", bold=False, italic=False, color="#000000", fill=None, align="right", borders=None):
        st = {"font": font, "size": 10.0, "bold": bold, "italic": italic, "color": color, "fill": fill, "align": align,
              "valign": "bottom", "wrap": False, "borders": borders or [None, None, None, None]}
        key = repr(st)
        if key not in index:
            index[key] = len(styles)
            styles.append(st)
        return index[key]

    def num(v, kind):
        if kind == "pct":
            return f"{v:.1f}%" if v >= 0 else f"({-v:.1f}%)"
        if kind == "x":
            return f"{v:.2f}x"
        s = f"{abs(v):,.1f}" if kind == "dec" else f"{abs(v):,.0f}"
        return f"({s})" if v < 0 else s

    cells, r = [], 0

    def add(label="", unit="", vals=None, kind="int", total=True, **look):
        nonlocal r
        lk = dict(look)
        if label:
            cells.append([r, 0, style(**{**lk, "align": "left"}), label])
        elif lk.get("fill"):
            cells.append([r, 0, style(**{**lk, "align": "left"}), ""])
        if unit or lk.get("fill"):
            cells.append([r, 1, style(font="Times New Roman", color="#6e6e6e", fill=lk.get("fill"), align="center"), unit])
        vals = list(vals) if vals is not None else []
        for j, v in enumerate(vals):
            cells.append([r, 2 + j, style(**lk), v if isinstance(v, str) else num(v, kind)])
        if vals and total and kind in ("int", "dec"):
            cells.append([r, 14, style(**{**lk, "bold": True}), num(sum(vals), kind)])
        elif lk.get("fill"):
            cells.append([r, 14, style(**lk), ""])
        r += 1

    sections = [
        ("Revenue build", ["Landscape maintenance", "Enhancements", "Snow and ice", "Irrigation services", "Tree care",
                           "Design and install", "Seasonal colour", "Other revenue"], 1),
        ("Cost of revenue", ["Direct labour", "Subcontractors", "Materials", "Fuel", "Equipment rental", "Vehicle costs", "Dump fees"], -1),
        ("Operating expenses", ["Branch salaries", "Corporate salaries", "Rent", "Insurance", "Marketing", "IT and software",
                                "Professional fees", "Travel", "Bad debt", "Other opex"], -1),
        ("Working capital", ["Accounts receivable", "Inventory", "Prepaid expenses", "Accounts payable", "Accrued liabilities"], 1),
        ("Debt schedule", ["Senior term loan", "Revolver", "Seller note", "Cash interest", "Mandatory amortisation", "Cash sweep"], -1),
    ]
    years = [f"FY{y}{'A' if y < 2026 else 'E'}" for y in range(2021, 2033)]
    add("Project Cedar: operating model", font="Georgia", bold=True)
    add("All figures in USD thousands unless stated. Draft, subject to diligence.", font="Times New Roman", color="#6e6e6e")
    r += 1
    while r < n_rows - 12:
        for title, items, sign in sections:
            if r >= n_rows - 12:
                break
            add(title, "", years, total=False, bold=True, color="#ffffff", fill="#1f3864")
            tot = np.zeros(12)
            for it in items:
                base = g.uniform(1100, 9000) * sign
                vals = base * np.cumprod(1 + g.normal(0.06, 0.05, 12))
                tot += vals
                if g.random() < 0.3:
                    add("  " + it, "$000", vals, color="#0000c0", fill="#fff2cc")
                else:
                    add("  " + it, "$000", vals)
            add("Total " + title.lower(), "$000", tot, bold=True, fill="#ddebf7", borders=[[1, "#000000"], None, None, None])
            add("  growth, %", "%", np.r_[0.0, (tot[1:] / tot[:-1] - 1) * 100], "pct", italic=True, color="#6e6e6e")
            add("  multiple of prior year", "x", np.r_[1.0, tot[1:] / tot[:-1]], "x", font="Courier New", color="#464646", fill="#f2f2f2")
            r += 1
    rows = [20.0] * max(r, 1)
    return {"v": 1, "sheets": [{"name": name, "hidden": False, "cols": cols, "rows": rows, "hidden_cols": [], "hidden_rows": [],
                                "merges": [], "freeze": [4, 1], "styles": styles, "cells": cells}]}
