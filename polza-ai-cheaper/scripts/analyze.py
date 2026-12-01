#!/usr/bin/env python3
"""Reduce a fetched catalog to cost-ranked rows. Writes rows.json and prints the top N."""
import argparse, glob, json, os

def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dir', default='.tmp/polza-ai', help='directory with page-*.raw')
    ap.add_argument('--context', type=int, default=262144)
    ap.add_argument('--output', type=int, default=16384)
    ap.add_argument('--hits', default='0,0.5,0.85')
    ap.add_argument('--top', type=int, default=20)
    a = ap.parse_args()

    hits = [float(x) for x in a.hits.split(',')]
    models = []
    for f in sorted(glob.glob(os.path.join(a.dir, 'page-*.raw'))):
        models += json.load(open(f))['data']

    rows = []
    for m in models:
        tp = m.get('top_provider') or {}
        p = tp.get('pricing') or {}
        prompt, completion = num(p.get('prompt_per_million')), num(p.get('completion_per_million'))
        if prompt is None or completion is None:
            continue
        ctx = m.get('context_length') or tp.get('context_length') or 0
        maxout = m.get('max_completion_tokens') or tp.get('max_completion_tokens') or 0
        if ctx < a.context or maxout < a.output:
            continue
        arch = m.get('architecture') or {}
        rows.append(dict(
            id=m['id'], name=m.get('name', ''), ctx=ctx, maxout=maxout,
            prompt=prompt, completion=completion,
            read=num(p.get('input_cache_read_per_million')),
            write=num(p.get('input_cache_write_per_million')),
            tiered='overrides' in p or 'tiers' in p,
            provider=tp.get('name'),
            vision='image' in arch.get('input_modalities', []),
            implicit_cache=(tp.get('capabilities') or {}).get('prompt_cache_implicit', {}).get('status'),
        ))

    def cost(r, h):
        fresh = 1 - h
        return ((r['prompt'] * fresh + (r['read'] or 0) * h + (r['write'] or 0) * fresh) * a.context / 1e6
                + r['completion'] * a.output / 1e6)

    out = os.path.join(a.dir, 'rows.json')
    json.dump(rows, open(out, 'w'), ensure_ascii=False, indent=1)

    for h in hits:
        print(f'\n=== TOP {a.top} @ {h*100:.0f}% CACHE HIT (in={a.context}, out={a.output}) ===')
        for r in sorted(rows, key=lambda x: cost(x, h))[:a.top]:
            print(f"{cost(r,h):8.3f} RUB | {r['id']:52s} | in {r['prompt']:8.3f} out {r['completion']:8.3f} "
                  f"read {str(r['read']):>9s} write {str(r['write']):>9s} | ctx {r['ctx']} maxout {r['maxout']}")
    print(f'\neligible rows: {len(rows)} -> {out}', flush=True)

if __name__ == '__main__':
    main()
