"""Check existing, unmodified repository snapshots without cloning or running HDL."""
from pathlib import Path
import argparse
from r2g_agent import project, rtl_search


def check(folder, repo, platform, filters, top, expected):
    path = folder / repo
    if not path.is_dir():
        raise FileNotFoundError(path)
    rows = rtl_search.designs_in(path, filters=filters, platform=platform)
    row, = [d for d in rows if d["top_candidates"] == [top]]
    print(repo, top, row["testbench_files"], row["platform_macros"], row["selectable"], row["missing_modules"])
    assert row["selectable"] == expected
    if expected:
        src = Path(row["path"])
        measured = rtl_search.source_metrics(src, project.find_hdl(src), top, platform)
        for k in ["has_testbench", "rtl_loc", "platform_macros", "missing_modules"]:
            assert measured[k] == row[k], (k, measured[k], row[k])
    return row


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Parent directory of the three local snapshots")
    root = parser.parse_args().folder
    uart = check(root, "ben-marshall__uart", "nangate45", {"testbench": "required"}, "impl_top", True)
    assert uart["testbench_files"] == ["test/tb.v"]
    cnn = check(root, "nghia226__cnn-accel-asic-flow", "nangate45", {"macros": "required"}, "myip_v1_0", True)
    assert cnn["macro_refs"] == ["fakeram45_1024x32"]
    g2 = check(root, "DeepDataFlow__G2_demo_sky130", "sky130hd", {}, "prim_ram_1p", False)
    assert g2["has_testbench"] is False and "fakeram_256x22" in g2["missing_modules"]
    print({p: rtl_search.catalog_info(p) for p in ("nangate45", "sky130hd", "asap7")})
