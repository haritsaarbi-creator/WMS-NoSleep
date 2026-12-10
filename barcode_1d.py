"""
barcode_1d.py
Generator barcode 1D standar Code 128 (Code Set B) dalam format SVG
untuk kebutuhan cetak label rak dan pembacaan scanner EZCODE 1D Cable.
"""

from __future__ import annotations

from html import escape

CODE128_PATTERNS: tuple[str, ...] = (
    "212222", "222122", "222221", "121223", "121322", "131222", "122213", "122312",
    "132212", "221213", "221312", "231212", "112232", "122132", "122231", "113222",
    "123122", "123221", "223211", "221132", "221231", "213212", "223112", "312131",
    "311222", "321122", "321221", "312212", "322112", "322211", "212123", "212321",
    "232121", "111323", "131123", "131321", "112313", "132113", "132311", "211313",
    "231113", "231311", "112133", "112331", "132131", "113123", "113321", "133121",
    "313121", "211331", "231131", "213113", "213311", "213131", "311123", "311321",
    "331121", "312113", "312311", "332111", "314111", "221411", "431111", "111224",
    "111422", "121124", "121421", "141122", "141221", "112214", "112412", "122114",
    "122411", "142112", "142211", "241211", "221114", "413111", "241112", "134111",
    "111242", "121142", "121241", "114212", "124112", "124211", "411212", "421112",
    "421211", "212141", "214121", "412121", "111143", "111341", "131141", "114113",
    "114311", "411113", "411311", "113141", "114131", "311141", "411131", "211412",
    "211214", "211232", "2331112",
)

START_B_CODE = 104
STOP_CODE = 106


def encode_code128b(text: str) -> list[int]:
    """Encode string ASCII (32..126) ke urutan nilai simbol Code 128 Set B."""
    clean = (text or "").strip()
    if not clean:
        raise ValueError("Barcode value cannot be empty.")

    values = [START_B_CODE]
    checksum = START_B_CODE
    for pos, ch in enumerate(clean, start=1):
        ascii_code = ord(ch)
        if ascii_code < 32 or ascii_code > 126:
            raise ValueError(f"Unsupported character '{ch}' for Code 128B barcode.")
        sym_val = ascii_code - 32
        values.append(sym_val)
        checksum += pos * sym_val

    values.append(checksum % 103)
    values.append(STOP_CODE)
    return values


def render_code128_svg(
    text: str,
    *,
    bar_width: float = 1.8,
    bar_height: int = 46,
    quiet_modules: int = 10,
    show_text: bool = False,
) -> str:
    """Menghasilkan SVG Code 128B siap cetak dan ramah scanner 1D kabel (EZCODE 1D Cable)."""
    codes = encode_code128b(text)
    patterns = [CODE128_PATTERNS[c] for c in codes]
    total_bar_modules = sum(int(d) for pat in patterns for d in pat)
    total_modules = total_bar_modules + (quiet_modules * 2)

    width = round(total_modules * bar_width, 2)
    text_area = 16 if show_text else 0
    height = bar_height + text_area + 4

    rects: list[str] = []
    x_mod = float(quiet_modules)
    for pat in patterns:
        for idx, digit in enumerate(pat):
            w_mod = int(digit)
            if idx % 2 == 0:  # indeks genap adalah bar hitam
                x_px = round(x_mod * bar_width, 2)
                w_px = round(w_mod * bar_width, 2)
                rects.append(f'<rect x="{x_px}" y="2" width="{w_px}" height="{bar_height}"/>')
            x_mod += w_mod

    safe_label = escape((text or "").strip())
    text_el = (
        f'<text x="{round(width / 2, 2)}" y="{bar_height + 15}" text-anchor="middle" '
        f'font-family="monospace" font-size="11" font-weight="700" fill="#0f172a">{safe_label}</text>'
        if show_text
        else ""
    )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="100%" height="{height}" role="img" aria-label="Code 128 barcode {safe_label}" '
        f'style="background:#ffffff;shape-rendering:crispEdges;">'
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>'
        f'<g fill="#000000">{"".join(rects)}</g>'
        f'{text_el}'
        f'</svg>'
    )
