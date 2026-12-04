"""Build the private MeetingAI Graphify report from versioned Python and JavaScript."""
import argparse
import base64
import hashlib
import re
import subprocess
from pathlib import Path

from graphify.analyze import god_nodes, suggest_questions, surprising_connections
from graphify.build import build_from_json
from graphify.cluster import cluster, score_all
from graphify.export import to_html, to_json
from graphify.extract import extract
from graphify.report import generate

INTEGRITY = "Ux6phic9PEHJ38YtrijhkzyJ8yQlH8i/+buBR8s3mAZOJrP1gwyvAcIYl3GWtpX1"
CDN = "https://unpkg.com/vis-network@9.1.6/standalone/umd/vis-network.min.js"


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("--git", required=True)
    parser.add_argument("--vis", type=Path, required=True, help="Verified standalone vis-network 9.1.6 bundle")
    parser.add_argument("--cache", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    tracked = subprocess.check_output([args.git, "ls-files", "-z", "--", "app", "tests", "scripts"], cwd=root)
    names = [Path(value.decode("utf-8")) for value in tracked.split(b"\0") if value]
    corpus = [root / name for name in names if name.suffix in {".py", ".js"}]
    if not corpus or any(p.is_symlink() or not p.resolve().is_relative_to(root) or not p.is_file() for p in corpus):
        raise SystemExit("El corpus de Graphify incluye una ruta inesperada.")
    asset = args.vis.read_bytes()
    if base64.b64encode(hashlib.sha384(asset).digest()).decode() != INTEGRITY:
        raise SystemExit("La librería visual no coincide con la integridad fijada por Graphify.")
    args.cache.mkdir(parents=True, exist_ok=True)
    raw = extract(corpus, cache_root=args.cache, root=root, parallel=False)
    graph = build_from_json(raw, root=str(root), directed=True)
    if not graph.number_of_nodes() or not graph.number_of_edges():
        raise SystemExit("El grafo estructural está vacío.")
    groups = cluster(graph)
    labels = {index: "Comunidad " + str(index) for index in groups}
    details = {"total_files":len(corpus), "total_words":sum(len(p.read_text(encoding="utf-8").split()) for p in corpus)}
    out = root / "graphify-out"
    out.mkdir(exist_ok=True)
    if not to_json(graph, groups, str(out / "graph.json"), force=True):
        raise SystemExit("No se pudo actualizar el grafo.")
    report = generate(graph, groups, score_all(graph, groups), labels, god_nodes(graph),
                      surprising_connections(graph, groups), details, {"input":0,"output":0}, str(root),
                      suggested_questions=suggest_questions(graph, groups, labels))
    report = report.replace("\n## Corpus Check", "\nAnálisis estructural local del código Python y JavaScript versionado. Corpus sin datos de reuniones.\n\n## Corpus Check", 1)
    (out / "GRAPH_REPORT.md").write_text(report, encoding="utf-8")
    html_path = out / "graph.html"
    if not to_html(graph, groups, str(html_path), community_labels=labels):
        raise SystemExit("No se pudo generar la visualización.")
    page = html_path.read_text(encoding="utf-8")
    expression = r'<script\s+src="' + re.escape(CDN) + r'"[^>]*></script>'
    bundle = asset.decode("utf-8").replace("</script", "<\\/script")
    page, matched = re.subn(expression, lambda _: "<script>" + bundle + "</script>", page)
    if matched != 1:
        raise SystemExit("No se pudo incrustar la biblioteca visual local.")
    page = page.replace("<head>", '<head><meta http-equiv="Content-Security-Policy" '
                        'content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; '
                        'img-src data:; connect-src \'none\'">', 1)
    html_path.write_text(page, encoding="utf-8")
    print(f"{len(corpus)} archivos, {graph.number_of_nodes()} nodos y {graph.number_of_edges()} relaciones")


if __name__ == "__main__":
    run()
