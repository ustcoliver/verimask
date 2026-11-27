"""Render publication-style booktabs table images (PNG and PDF) for VeriMask."""

import csv
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

from .render import serif_style


def _is_numeric_cell(text):
    s = str(text).strip()
    if not s:
        return False
    cleaned = (
        s.replace(",", "")
        .replace(".", "")
        .replace("-", "")
        .replace("–", "")
        .replace("+", "")
        .replace("/", "")
        .replace("%", "")
        .replace("±", "")
        .replace(" ", "")
    )
    return bool(cleaned) and cleaned.isdigit()


def _format_range(lo, hi, *, comma=True):
    def fmt(v):
        return f"{int(v):,}" if comma else str(v)

    return fmt(lo) if int(lo) == int(hi) else f"{fmt(lo)}–{fmt(hi)}"


def render_table(
    title,
    headers,
    rows,
    out_stem,
    *,
    subtitle=None,
    footnote=None,
    alignments=None,
    group_headers=None,
    highlight_rows=None,
    formats=("png", "pdf"),
):
    """Draw a booktabs-style table and save both .png (300 DPI) and .pdf."""
    out_stem = Path(out_stem)
    out_stem.parent.mkdir(parents=True, exist_ok=True)
    ncols = len(headers)
    if alignments is None:
        alignments = [
            "right" if rows and all(_is_numeric_cell(r[j]) for r in rows) else "left"
            for j in range(ncols)
        ]
    highlight = set(highlight_rows or ())

    # Character-based column widths (in inches) for deterministic non-overlapping layout.
    char_lens = [
        max(len(str(headers[j])), *(len(str(r[j])) for r in rows)) if rows else len(str(headers[j]))
        for j in range(ncols)
    ]
    if group_headers:
        for start, end, label in group_headers:
            span = sum(char_lens[start : end + 1])
            needed = len(label) + 4
            if span < needed:
                extra = (needed - span + (end - start)) // (end - start + 1)
                for j in range(start, end + 1):
                    char_lens[j] += extra

    col_widths = [max(0.75, 0.086 * c + 0.28) for c in char_lens]
    total_w = sum(col_widths)
    col_x = []
    acc = 0.0
    for w in col_widths:
        col_x.append((acc, acc + w))
        acc += w

    pad_top = 0.14
    pad_bot = 0.12
    title_h = 0.34 if title else 0.0
    subtitle_h = 0.24 if subtitle else 0.0
    gap_after_title = 0.10 if (title or subtitle) else 0.0
    group_h = 0.30 if group_headers else 0.0
    header_h = 0.34
    row_h = 0.28
    foot_h = 0.26 if footnote else 0.0
    total_h = pad_top + title_h + subtitle_h + gap_after_title + group_h + header_h + len(rows) * row_h + foot_h + pad_bot

    serif_style()
    with plt.rc_context(
        {
            "font.size": 9.2,
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
            "svg.fonttype": "none",
        }
    ):
        fig, ax = plt.subplots(figsize=(total_w, total_h))
        fig.patch.set_facecolor("white")
        ax.set_facecolor("white")
        ax.set_xlim(0.0, total_w)
        ax.set_ylim(0.0, total_h)
        ax.axis("off")
        fig.subplots_adjust(left=0.0, right=1.0, top=1.0, bottom=0.0)

        y = total_h - pad_top
        if title:
            ax.text(
                0.04,
                y - title_h * 0.55,
                title,
                ha="left",
                va="center",
                fontsize=11.0,
                fontweight="bold",
                color="#14181D",
            )
            y -= title_h
        if subtitle:
            ax.text(
                0.04,
                y - subtitle_h * 0.45,
                subtitle,
                ha="left",
                va="center",
                fontsize=8.5,
                color="#4A5568",
            )
            y -= subtitle_h
        y -= gap_after_title

        # Top rule
        ax.plot([0.0, total_w], [y, y], color="#1E242B", linewidth=1.35, clip_on=False)

        if group_headers:
            y_grp = y - group_h * 0.52
            for start, end, label in group_headers:
                x0 = col_x[start][0]
                x1 = col_x[end][1]
                ax.text(
                    (x0 + x1) / 2.0,
                    y_grp,
                    label,
                    ha="center",
                    va="center",
                    fontsize=9.3,
                    fontweight="bold",
                    color="#1E242B",
                )
                ax.plot(
                    [x0 + 0.08, x1 - 0.08],
                    [y - group_h + 0.03, y - group_h + 0.03],
                    color="#5A6675",
                    linewidth=0.75,
                )
            y -= group_h

        # Column headers
        y_hdr = y - header_h * 0.52
        cell_pad = 0.12
        for j, h in enumerate(headers):
            x0, x1 = col_x[j]
            ha = alignments[j]
            tx = x0 + cell_pad if ha == "left" else (x1 - cell_pad if ha == "right" else (x0 + x1) / 2.0)
            ax.text(
                tx,
                y_hdr,
                str(h),
                ha=ha,
                va="center",
                fontsize=9.2,
                fontweight="bold",
                color="#1E242B",
            )
        y -= header_h
        ax.plot([0.0, total_w], [y, y], color="#1E242B", linewidth=0.9, clip_on=False)

        # Body rows
        for idx, row in enumerate(rows):
            y_row_top = y
            y_row_bot = y - row_h
            is_hi = idx in highlight
            if is_hi:
                ax.add_patch(
                    Rectangle(
                        (0.0, y_row_bot),
                        total_w,
                        row_h,
                        facecolor="#EAF0F6",
                        edgecolor="none",
                        zorder=0,
                    )
                )
                if idx > 0:
                    ax.plot([0.0, total_w], [y_row_top, y_row_top], color="#8A99AA", linewidth=0.65)
            elif idx % 2 == 1:
                ax.add_patch(
                    Rectangle(
                        (0.0, y_row_bot),
                        total_w,
                        row_h,
                        facecolor="#F7F9FB",
                        edgecolor="none",
                        zorder=0,
                    )
                )
            y_mid = (y_row_top + y_row_bot) / 2.0
            for j, val in enumerate(row):
                x0, x1 = col_x[j]
                ha = alignments[j]
                tx = x0 + cell_pad if ha == "left" else (x1 - cell_pad if ha == "right" else (x0 + x1) / 2.0)
                ax.text(
                    tx,
                    y_mid,
                    str(val),
                    ha=ha,
                    va="center",
                    fontsize=8.9,
                    fontweight="bold" if is_hi else "normal",
                    color="#14181D",
                )
            y = y_row_bot

        # Bottom rule
        ax.plot([0.0, total_w], [y, y], color="#1E242B", linewidth=1.35, clip_on=False)

        if footnote:
            ax.text(
                0.04,
                y - foot_h * 0.58,
                footnote,
                ha="left",
                va="center",
                fontsize=7.8,
                color="#52606D",
            )

        saved = []
        for ext in formats:
            target = out_stem.with_suffix("." + ext)
            fig.savefig(
                target,
                dpi=300,
                bbox_inches="tight",
                pad_inches=0.14,
                facecolor="white",
            )
            saved.append(target)
        plt.close(fig)
    return saved


def render_verification_table(
    rows,
    out_stem,
    *,
    subtitle="Median of three Osaka transactions per circuit/backend",
    formats=("png", "pdf"),
):
    """Render Table III (proof verification Gas decomposition)."""
    order = [("groth16", "ch1"), ("groth16", "ro"), ("plonk", "ch1"), ("plonk", "ro")]
    by_key = {(r["backend"], r["circuit"]): r for r in rows}
    cols = [by_key[k] for k in order]
    headers = ["Component", "Groth16 CH", "Groth16 RO", "PLONK CH", "PLONK RO"]
    metrics = [
        ("Public inputs", "public_inputs"),
        ("Pairing", "pairing"),
        ("Scalar mul.", "scalar_mul"),
        ("Storage", "storage"),
        ("Other", "other"),
        ("Total", "total"),
    ]
    body = [[label] + [f"{int(c[key]):,}" for c in cols] for label, key in metrics]
    return render_table(
        "Table III: On-Chain Proof Verification Cost Breakdown",
        headers,
        body,
        out_stem,
        subtitle=subtitle,
        alignments=["left", "right", "right", "right", "right"],
        highlight_rows={len(body) - 1},
        formats=formats,
    )


def render_operations_table(
    rows,
    out_stem,
    *,
    subtitle="Ethereum (Cancun deploy / Osaka exec.) and zkSync Era Sepolia (Native EraVM)",
    footnote="Norm. divides by adopted RO median. Est. USD uses 0.1868 (Ethereum) / 0.04525 (zkSync) Gwei and 2,672.60 USD/ETH.",
    formats=("png", "pdf"),
):
    """Render Table IV (on-chain protocol operations across Ethereum and zkSync)."""
    headers = ["Operation", "Gas", "Norm.", "Est. USD", "Gas", "Norm.", "Est. USD"]
    body = []
    for r in rows:
        eth_gas = r["ethereum_gas"].replace("--", "–") if "ethereum_gas" in r else _format_range(r["ethereum_min_gas"], r["ethereum_max_gas"])
        zk_gas = r["zksync_gas"].replace("--", "–") if "zksync_gas" in r else _format_range(r["zksync_min_gas"], r["zksync_max_gas"])
        body.append(
            [
                r["operation"],
                eth_gas,
                r["ethereum_norm"].replace("--", "–"),
                r["ethereum_usd"].replace("--", "–"),
                zk_gas,
                r["zksync_norm"].replace("--", "–"),
                r["zksync_usd"].replace("--", "–"),
            ]
        )
    return render_table(
        "Table IV: On-Chain Protocol Operation Costs",
        headers,
        body,
        out_stem,
        subtitle=subtitle,
        footnote=footnote,
        alignments=["left", "right", "right", "right", "right", "right", "right"],
        group_headers=[(1, 3, "Ethereum (EVM)"), (4, 6, "zkSync (EraVM)")],
        formats=formats,
    )


def render_ved_100k_table(rows, summary, out_stem, *, formats=("png", "pdf")):
    """Render the 100,000-record VED batch proving table."""
    headers = ["Run", "Gen. (s)", "Records/s", "Proofs/s", "CPU Util. (%)", "Verify (s)", "Accepted"]
    body = []
    for r in rows:
        body.append(
            [
                f"Run {r['repeat']}",
                f"{float(r['generation_seconds']):,.2f}",
                f"{float(r['records_per_second']):.2f}",
                f"{float(r['proofs_per_second']):.2f}",
                f"{float(r['cpu_utilization_percent']):.2f}",
                f"{float(r['verification_seconds']):.2f}",
                "Pass" if str(r.get("accepted", True)).lower() in ("true", "1", "yes") else "Fail",
            ]
        )
    highlight = set()
    if summary and "statistics" in summary:
        st = summary["statistics"]
        body.append(
            [
                "Mean +/- SD",
                f"{st['generation_seconds']['mean']:,.2f} +/- {st['generation_seconds']['sample_sd']:.2f}",
                f"{summary['records_per_second']:.2f}",
                f"{summary['proofs_per_second']:.2f}",
                f"{st['cpu_utilization_percent']['mean']:.2f}",
                f"{st['verification_seconds']['mean']:.2f}",
                "3/3 Pass",
            ]
        )
        highlight.add(len(body) - 1)
    return render_table(
        "100,000-Record VED Batch Proving (Shared-RO, Single GPU)",
        headers,
        body,
        out_stem,
        subtitle="400,000 CH + 100,000 RO Groth16 proofs per run; 48 physical cores / 96 threads",
        alignments=["left", "right", "right", "right", "right", "right", "center"],
        highlight_rows=highlight,
        formats=formats,
    )


def render_csv_table(csv_path, out_stem, *, title=None, subtitle=None, formats=("png", "pdf")):
    """Render any generic CSV file into booktabs PNG and PDF images."""
    csv_path = Path(csv_path)
    with csv_path.open(encoding="utf-8", newline="") as stream:
        raw_rows = list(csv.DictReader(stream))
    if not raw_rows:
        raise ValueError(f"Empty CSV: {csv_path}")
    raw_headers = list(raw_rows[0].keys())
    headers = [h.replace("_", " ").strip().title() for h in raw_headers]
    body = []
    for row in raw_rows:
        formatted = []
        for h in raw_headers:
            val = row[h]
            if val.isdigit() and len(val) >= 4 and "repeat" not in h.lower() and "round" not in h.lower():
                formatted.append(f"{int(val):,}")
            else:
                formatted.append(val.replace("--", "–"))
        body.append(formatted)
    if title is None:
        title = csv_path.stem.replace("-", " ").replace("_", " ").title()
    return render_table(title, headers, body, out_stem, subtitle=subtitle, formats=formats)
