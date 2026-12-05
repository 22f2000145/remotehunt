"""Render a resume (YAML) to an ATS-friendly one-page PDF with WeasyPrint.

  python run.py resume                    -> resume/out/Atul_Pandey_Resume.pdf
  python run.py resume path/to/other.yaml -> tailored versions (step 2)
"""
import html
import re
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader
from markupsafe import Markup

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "resume"


def md(text):
    """Tiny markdown: **bold** and [text](url). Everything else is escaped."""
    s = html.escape(str(text or ""), quote=False)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
               lambda m: f'<a href="{html.escape(m.group(2))}">{m.group(1)}</a>', s)
    return Markup(s)


def render(data_path=None, out_path=None):
    from weasyprint import HTML
    data_path = Path(data_path or RES / "base.yaml")
    r = yaml.safe_load(data_path.read_text())
    env = Environment(loader=FileSystemLoader(str(RES)), autoescape=True)
    env.filters["md"] = md
    tpl = env.get_template("template.html")
    out_path = Path(out_path or RES / "out" / (r["name"].replace(" ", "_") + "_Resume.pdf"))
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Largest layout that fits on one page: shrink font/spacing step by step.
    for size, gap, margin, lh in [(10.5, 3.5, 11, 1.2), (10.5, 3, 10, 1.15), (10.25, 3, 10, 1.15),
                                  (10, 2.5, 9, 1.15), (10, 2, 8, 1.12), (9.75, 2, 8, 1.12),
                                  (9.5, 2, 8, 1.1)]:
        doc = HTML(string=tpl.render(r=r, size=size, gap=gap, margin=margin, lh=lh),
                   base_url=str(RES)).render()
        if len(doc.pages) == 1:
            break
    doc.write_pdf(out_path)
    return out_path, len(doc.pages), size
