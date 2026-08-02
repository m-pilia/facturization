"""Render a YAML invoice into a PDF via a LaTeX template.

All monetary amounts (per-line net/VAT/gross and the totals) are computed and
formatted here, so the bundled template stays plain LaTeX. Jinja2 fills the
template using LaTeX-friendly delimiters (`<< var >>`, `<% block %>`), then
pdflatex compiles the rendered .tex.
"""

import argparse
import datetime
import re
import subprocess
import sys
from decimal import ROUND_HALF_UP, Decimal
from importlib.resources import files
from pathlib import Path

import yaml
from jinja2 import Environment

CENTS = Decimal("0.01")
SEPARATORS = {"dot": ".", "comma": ","}
TEMPLATE_NAME = "template.tex"

_TEX_SPECIALS = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}
_TEX_RE = re.compile("|".join(re.escape(k) for k in _TEX_SPECIALS))


def tex_escape(value):
    return _TEX_RE.sub(lambda m: _TEX_SPECIALS[m.group()], str(value))


def tex_block(value):
    """Turn a multi-line note into LaTeX: blank lines start a new paragraph,
    single line breaks become `\\`. Content is escaped."""
    paragraphs = re.split(r"\n\s*\n", str(value).strip("\n"))
    rendered = []
    for para in paragraphs:
        lines = [tex_escape(ln.strip()) for ln in para.splitlines() if ln.strip()]
        rendered.append(" \\\\\n".join(lines))
    return "\n\n".join(rendered)


def format_date(value):
    if isinstance(value, (datetime.date, datetime.datetime)):
        return f"{value.strftime('%B')} {value.day}, {value.year}"
    return str(value)


def build_environment(decimal_sep):
    def money(value):
        return f"{value:.2f}".replace(".", decimal_sep)

    env = Environment(
        block_start_string="<%",
        block_end_string="%>",
        variable_start_string="<<",
        variable_end_string=">>",
        comment_start_string="<#",
        comment_end_string="#>",
        trim_blocks=True,
        lstrip_blocks=True,
        autoescape=False,
    )
    env.filters["tex"] = tex_escape
    env.filters["texblock"] = tex_block
    env.filters["date"] = format_date
    env.filters["money"] = money
    return env


def money_amount(value):
    return Decimal(str(value)).quantize(CENTS, ROUND_HALF_UP)


def party(raw):
    """Normalise a sender/recipient into address lines plus two aligned groups
    of colon-introduced fields: registration and contacts."""
    raw = raw or {}
    address = list(raw.get("address") or [])

    registration = []
    for label, key in (
        ("VAT ID", "vat_identification_number"),
        ("Corp. reg. no.", "company_registration_number"),
        ("Tax code", "tax_code"),
    ):
        if raw.get(key):
            registration.append((label, raw[key]))

    contacts = []
    for label, key in (("e-mail", "email"), ("Phone", "phone")):
        if raw.get(key):
            contacts.append((label, raw[key]))

    return {"address": address, "registration": registration, "contacts": contacts}


def compute(data):
    """Attach per-line net/VAT/gross amounts and the totals to the context."""
    items = []
    total_net = total_vat = Decimal("0")
    any_reverse_charge = False
    for service in data.get("service") or []:
        quantity = Decimal(str(service.get("quantity", 1)))
        unit_price = money_amount(service.get("unit_price", 0))
        net = money_amount(quantity * unit_price)
        rate = Decimal(str(service.get("vat", 0) or 0))
        vat = money_amount(net * rate / 100)
        reverse_charge = bool(service.get("reverse_charge"))
        any_reverse_charge = any_reverse_charge or reverse_charge
        items.append(
            {
                "description": service.get("description", ""),
                "details": service.get("details") or [],
                "rate": f"{rate:g}",
                "quantity": f"{quantity:g}",
                "unit_price": unit_price,
                "reverse_charge": reverse_charge,
                "net": net,
                "vat": vat,
                "gross": net + vat,
            }
        )
        total_net += net
        total_vat += vat

    data["items"] = items
    data["any_reverse_charge"] = any_reverse_charge
    data["totals"] = {
        "net": total_net,
        "vat": total_vat,
        "gross": total_net + total_vat,
    }
    # `from`/`to` are Jinja-unfriendly names (`from` is a keyword); expose them
    # as sender/recipient for the template.
    data["sender"] = party(data.pop("from", None))
    data["recipient"] = party(data.pop("to", None))
    return data


def render(data):
    separator = data.get("separator")
    if separator not in SEPARATORS:
        sys.exit("input: 'separator' is required and must be 'dot' or 'comma'")

    compute(data)
    source = files("facturization").joinpath(TEMPLATE_NAME).read_text(encoding="utf-8")
    env = build_environment(decimal_sep=SEPARATORS[separator])
    return env.from_string(source).render(**data)


def compile_pdf(tex_path):
    for _ in range(2):
        try:
            result = subprocess.run(
                ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", tex_path.name],
                cwd=tex_path.parent,
            )
        except FileNotFoundError:
            sys.exit("pdflatex not found: install a TeX distribution (e.g. TeX Live)")
        if result.returncode != 0:
            sys.exit(f"pdflatex failed (see {tex_path.with_suffix('.log')})")


def build(input_path, output_dir):
    if not input_path.is_file():
        sys.exit(f"input file not found: {input_path}")

    data = yaml.safe_load(input_path.read_text(encoding="utf-8")) or {}
    tex = render(data)

    output_dir.mkdir(parents=True, exist_ok=True)
    tex_path = output_dir / f"{input_path.stem}.tex"
    tex_path.write_text(tex, encoding="utf-8")
    compile_pdf(tex_path)

    print(f"Wrote {tex_path.with_suffix('.pdf')}")


def main():
    parser = argparse.ArgumentParser(
        prog="facturization",
        description="Generate a PDF invoice from a YAML description.",
    )
    parser.add_argument("input", type=Path, help="path to the input YAML file")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path.cwd(),
        help="folder for the generated files (default: current directory)",
    )
    args = parser.parse_args()
    build(args.input, args.output_dir)


if __name__ == "__main__":
    main()
