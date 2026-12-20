"""Lancer :
    python -m evals.run --offline                 # rejoue les enregistrements (CI, sans clé API)
    python -m evals.run --live                    # appelle les vrais modèles (LLM_CHAIN / ANTHROPIC_API_KEY)
    python -m evals.run --live --record           # idem + remplace les enregistrements par les vraies sorties
Options : --summary FICHIER (ajoute un rapport Markdown, ex. $GITHUB_STEP_SUMMARY), --json FICHIER
Code de sortie 1 si un seuil de thresholds.json n'est pas respecté."""
import argparse
import json
import os
import sys

# Les évaluations n'utilisent pas la base : valeurs factices pour que la configuration se charge.
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("JWT_SECRET", "eval-only-secret-eval-only-secret-0000")

from . import metrics, runner  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--offline", action="store_true")
    g.add_argument("--live", action="store_true")
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--summary")
    ap.add_argument("--json")
    args = ap.parse_args(argv)

    cases = metrics.load_cases()
    if args.live:
        from app.config import settings
        from app.llm.client import ResilientLLM
        from app.llm.providers import build_chain
        chain = build_chain()
        if not chain:
            print("No model configured: set ANTHROPIC_API_KEY (and optionally LLM_CHAIN).", file=sys.stderr)
            return 2
        llm = ResilientLLM(chain)
        result = runner.evaluate(cases, lambda c: llm)
        if args.record:
            for cid, o in result["_outcomes"].items():
                path = runner.HERE / "recordings" / f"{cid}.json"
                path.write_text(json.dumps({"_note": f"Recorded from {o.llm.provider}:{o.llm.model}",
                                            "tool_input": o.llm.parsed.model_dump()}, indent=2, ensure_ascii=False) + "\n")
            print(f"Recorded {len(result['_outcomes'])} outputs.")
        mode = f"live: {settings.llm_chain}"
    else:
        result = runner.evaluate(cases, runner.offline_llm)
        mode = "offline replay"

    report = metrics.markdown_report(result["metrics"], result["cases"], result["failures"], mode)
    print(report)
    if args.summary:
        with open(args.summary, "a") as f:
            f.write(report)
    if args.json:
        with open(args.json, "w") as f:
            json.dump({k: v for k, v in result.items() if not k.startswith("_")}, f, indent=2)
    return 1 if result["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
