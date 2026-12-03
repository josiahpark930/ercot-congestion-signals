"""Record small real-document fixtures from the local raw store (rows trimmed, headers intact)."""

import datetime as dt
import json
from pathlib import Path

from ercot_signal.catalog import Catalog, Doc
from ercot_signal.config import load_config
from ercot_signal.normalise import doc_payload

KEEP = {"HB_NORTH", "HB_WEST", "LZ_NORTH"}
WANT = [
    ("rt_spp", "2026-11-01T05:50:00", "2026-11-01T08:10:00"),
    ("dam_spp", "2026-10-31T00:00:00", "2026-11-01T00:00:00"),
    ("dam_spp", "2026-03-07T00:00:00", "2026-03-08T00:00:00"),
    ("load_fcst_wz", "2026-10-31T14:30:00", "2026-10-31T14:31:00"),
    ("load_fcst_fz", "2026-03-07T15:30:00", "2026-03-07T15:31:00"),
    ("wind_region", "2026-11-01T05:55:00", "2026-11-01T05:56:00"),
    ("solar_region", "2026-03-08T06:55:00", "2026-03-08T06:56:00"),
    ("sced_shadow", "2026-11-01T06:00:00", "2026-11-01T08:10:00"),
    ("dam_shadow", "2026-10-31T00:00:00", "2026-11-01T00:00:00"),
    ("dam_spp_corr", "2026-11-18T00:00:00", "2026-11-19T00:00:00"),
    ("rt_spp_corr", "2026-09-01T00:00:00", "2026-09-02T00:00:00"),
]


def trim(source: str, text: str) -> str:
    """Drop most rows; keep the header and representative rows."""
    lines = text.splitlines()
    if "spp" in source:
        body = [x for x in lines[1:] if KEEP & {c.strip() for c in x.split(",")}]
    elif source == "load_fcst_wz":
        body = [x for x in lines[1:] if x.startswith(("10/31", "11/01")) and ",Y," in x][:60]
        body += [x for x in lines[1:] if ",A3,N," in x][:3]
    elif source in {"sced_shadow", "dam_shadow"}:
        body = lines[1:12]
        seen: set[tuple[str, str]] = set()
        for x in lines[1:]:  # one row per distinct hour label
            k = (x.split(",")[1], x.split(",")[-1])
            if k not in seen:
                seen.add(k)
                body.append(x)
        body = list(dict.fromkeys(body))
    else:
        body = lines[1:]
    return "\n".join([lines[0], *body]) + "\n"


def main() -> None:
    """Write tests/fixtures/docs.json."""
    cfg = load_config()
    cat = Catalog(cfg.data_dir)
    out = []
    for source, a, b in WANT:
        emil = cfg.sources[source].emil_id
        rows = cat.db.execute(
            f"SELECT {cat.COLS} FROM docs WHERE emil_id=? AND posted_at>=? AND posted_at<?"
            " AND sha IS NOT NULL ORDER BY doc_id",
            (emil, a, b),
        ).fetchall()
        assert rows, (source, a)
        for r in rows:
            d = Doc(*r)
            name, body = doc_payload(cat, d, {})
            local = dt.datetime.fromisoformat(d.posted_at)
            out.append(
                {
                    "source": source,
                    "doc_id": d.doc_id,
                    "name": d.name,
                    "posted_at": local.isoformat(),
                    "file": name,
                    "text": trim(source, body.decode()),
                }
            )
    Path("tests/fixtures/docs.json").write_text(json.dumps(out, indent=0))
    print(len(out), "documents")


if __name__ == "__main__":
    main()
