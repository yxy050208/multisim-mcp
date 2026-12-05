"""Prepare anonymous low-voltage ECO tickets and seal their independent engineering labels."""
import argparse
import hashlib
import json
from pathlib import Path
import random
import re
import shutil
import uuid
from urllib.parse import quote
from urllib.request import urlopen

from multisim_mcp.kicad_records import document, properties

HERE = Path(__file__).resolve().parent
# Positives name changed BOM, pad nets, new rule findings, or voltage changes >10 mV.
# Rules include schematic/board parity. A decrease in old findings is not a new finding.
CASES = {
    "adc16": [
        ("unchanged", [], ()),
        ("double ALERT pull-up on schematic and PCB", [("value", "R1", "20k", "both")], ("bom","simulation")),
        ("break an ALERT track", [("cut", "ALERT{slash}RDY")], ("drc",)),
        ("leave an orphan schematic wire", [("wire",)], ("erc",)),
    ],
    "io": [
        ("drawing revision update", [("title",)], ()),
        ("change an I2C pull-up outside the RESET fixture", [("value", "R1", "4.7k", "both")], ("bom",)),
        ("cross two GPIO package pads", [("swap", "U1", "1", "2")], ("pins","drc")),
        ("assembled RESET differs from schematic plus floating wire",
         [("value", "R5", "22k", "pcb"),("wire",)], ("bom","erc","drc","simulation")),
    ],
    "adc24": [
        ("reformatted PCB source", [("format",)], ()),
        ("small RESET pull-up change below voltage tolerance", [("value", "R5", "10.01k", "both")], ("bom",)),
        ("cross the Qwiic data and clock pads and leave an orphan wire",
         [("swap","J1","3","4"),("wire",)], ("pins","erc","drc")),
        ("substitute RESET pull-up on both drawings", [("value","R5","4.7k","both")], ("bom","simulation")),
    ],
}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, data):
    # Round one was sealed on Windows. Use its wire bytes on every host.
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\r\n")


def source_cache(cache, key, source):
    for name, sha in source["files"].items():
        path = cache/key/name
        if not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            url = f"https://raw.githubusercontent.com/{source['repository']}/{source['commit']}/{quote(name)}"
            with urlopen(url, timeout=40) as response:
                body = response.read()
            if hashlib.sha256(body).hexdigest() != sha:
                raise ValueError(f"Upstream hash differs for {name}")
            path.write_bytes(body)
        if digest(path) != sha:
            raise ValueError(f"Cached source differs: {key}/{name}")


def apply_edits(source, edits):
    for a, b, text in sorted(edits, reverse=True):
        source = source[:a] + text + source[b:]
    return source


def field(obj, name):
    rec = properties(obj).get(name)
    if rec is None:
        rec = next((r for r in obj.children("fp_text") if r.values(2)[1].lower() == name.lower()), None)
    return rec


def instance(root, ref, kind):
    matches = []
    for obj in root.children(kind):
        rec = field(obj, "Reference")
        if rec and rec.values(3)[2] == ref:
            matches.append(obj)
    if len(matches) != 1:
        raise ValueError(f"Expected one instance of {ref} in {kind}, found {len(matches)}")
    return matches[0]


def change(path, action, sync_instances):
    src = path.read_text(encoding="utf-8")
    pcb = path.suffix == ".kicad_pcb"
    root = document(src, "kicad_pcb" if pcb else "kicad_sch")
    edits = []
    if action[0] == "value":
        obj = instance(root, action[1], "footprint" if pcb else "symbol")
        v = field(obj, "Value").tokens(3)[2]
        assert v[1] == '"10k"'
        edits.append((v.start(1), v.end(1), json.dumps(action[2])))
        if sync_instances and not pcb:
            for group in root.children("symbol_instances"):
                for row in group.children("path"):
                    if next(row.children("reference")).values(2)[1] == action[1]:
                        old = next(row.children("value")).tokens(2)[1]
                        edits.append((old.start(1), old.end(1), json.dumps(action[2])))
    elif action[0] == "swap":
        obj = instance(root, action[1], "footprint")
        pads = {p.values(2)[1]: next(p.children("net"), None) for p in obj.children("pad")}
        a, b = (pads[i] for i in action[2:])
        assert a.values(3)[2] != b.values(3)[2]
        edits.extend([(a.start,a.end,src[b.start:b.end]), (b.start,b.end,src[a.start:a.end])])
    elif action[0] == "cut":
        net = next(n.values(3)[1] for n in root.children("net") if n.values(3)[2] == action[1])
        segs = [s for s in root.children("segment") if next(s.children("net")).values(2)[1] == net]
        def length(s):
            a,b = (next(s.children(k)).values(3)[1:] for k in ("start","end"))
            return sum((float(x)-float(y))**2 for x,y in zip(a,b))
        segment = max(segs, key=length)
        edits.append((segment.start, segment.end, ""))
    elif action[0] == "wire":
        wire = next(root.children("wire"))
        pts = next(wire.children("pts"))
        uid = next(wire.children("uuid")).tokens(2)[1]
        template = apply_edits(src[wire.start:wire.end], [
            (pts.start-wire.start, pts.end-wire.start, "(pts (xy 27.94 186.69) (xy 38.1 186.69))"),
            (uid.start(1)-wire.start, uid.end(1)-wire.start, str(uuid.uuid5(uuid.NAMESPACE_URL, path.name+"/isolated")))])
        edits.append((root.end-1, root.end-1, "\n"+template+"\n"))
    elif action[0] == "title":
        title = next(root.children("title_block"), None)
        if title is None:
            paper = next(root.children("paper"))
            edits.append((paper.end, paper.end, '\n(title_block (rev "B"))'))
        else:
            rev = next(title.children("rev"), None)
            if rev:
                edits.append((rev.start, rev.end, '(rev "B")'))
            else:
                edits.append((title.end-1,title.end-1,' (rev "B")'))
    elif action[0] == "format":
        edits.append((root.end, root.end, "\n\n"))
    else:
        raise ValueError(action)
    updated = apply_edits(src, edits)
    assert updated != src
    path.write_text(updated, encoding="utf-8", newline="\r\n")


def prepare(cache, output, seed, sync_instances=False):
    sources = json.loads((HERE/"sources.json").read_bytes())
    for name, spec in sources.items():
        source_cache(cache, name, spec)
    output.mkdir(parents=True, exist_ok=False)
    public, sealed = output/"inbox", output/"sealed"
    public.mkdir(); sealed.mkdir()
    jobs = [(board, *case) for board, cases in CASES.items() for case in cases]
    random.Random(seed).shuffle(jobs)
    tickets, labels = [], {}
    for i, (board, description, actions, expected) in enumerate(jobs, 1):
        source = sources[board]
        ticket = f"ECO-{i:02d}"
        folder = public/ticket
        project = Path(source["project"])
        for side in ("before", "after"):
            work = folder/side
            work.mkdir(parents=True)
            for suffix in (".kicad_sch", ".kicad_pcb", ".kicad_pro"):
                path = (cache/board/project).with_suffix(suffix)
                shutil.copyfile(path, work/path.name)
        for action in actions:
            suffixes = [".kicad_sch"] if action[0] in ("wire","title") else [".kicad_pcb"]
            if action[0] == "value" and action[3] == "both":
                suffixes.append(".kicad_sch")
            for suffix in suffixes:
                change((folder/"after"/project.name).with_suffix(suffix), action, sync_instances)
        pcb = project.name+".kicad_pcb"
        tickets.append({"id":ticket,"source":board,"pcb":pcb,"dc_fixture":source["fixture"],
                        "inputs":{f.relative_to(folder).as_posix():digest(f) for f in sorted(folder.glob("*/*"))}})
        labels[ticket] = {"source":board,"intervention":description,"positive":list(expected)}
    save(public/"tickets.json", tickets)
    save(sealed/"labels.json", labels)
    save(output/"commitment.json", {"labels_sha256":digest(sealed/"labels.json"),"tickets_sha256":digest(public/"tickets.json"),
                                    "seed":seed,"jobs":len(tickets),"sources_sha256":digest(HERE/"sources.json")})


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("cache", type=Path); p.add_argument("output", type=Path)
    p.add_argument("--seed", type=int, default=20261205)
    p.add_argument("--sync-legacy-instances", action="store_true",
                   help="synchronize pre-KiCad-7 instance values on new experiments; omit to replay round one")
    args=p.parse_args()
    prepare(args.cache, args.output, args.seed, args.sync_legacy_instances)
