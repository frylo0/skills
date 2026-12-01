#!/usr/bin/env python3
"""Build the final markdown verdict table from rows.json plus a benchmark map."""
import argparse, json

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--rows', default='.tmp/polza-ai/rows.json')
    ap.add_argument('--bench', default='.tmp/polza-ai/bench.json',
                    help='JSON: {"model/id": {"benchlm": "...", "aa": "..."}}')
    ap.add_argument('--context', type=int, default=262144)
    ap.add_argument('--output', type=int, default=16384)
    ap.add_argument('--hits', default='0,0.5,0.85')
    ap.add_argument('--order', default='', help='comma-separated model ids in display order; default = cheapest at top hit rate')
    ap.add_argument('--out', default='.tmp/polza-ai/verdict-table.md')
    a = ap.parse_args()

    rows = {r['id']: r for r in json.load(open(a.rows))}
    try:
        bench = json.load(open(a.bench))
    except FileNotFoundError:
        bench = {}
    hits = [float(x) for x in a.hits.split(',')]
    top_hit = hits[-1]

    def cost(r, h):
        fresh = 1 - h
        return ((r['prompt'] * fresh + (r['read'] or 0) * h + (r['write'] or 0) * fresh) * a.context / 1e6
                + r['completion'] * a.output / 1e6)

    order = [x for x in a.order.split(',') if x] or [r['id'] for r in sorted(rows.values(), key=lambda x: cost(x, top_hit))]

    head = '| model | in RUB/M | out RUB/M | cache read | disc | ' + ' | '.join(f'{h*100:.0f}%' for h in hits) + ' | ctx | BenchLM | AA index |'
    sep = '|' + '|'.join(['---'] + ['---:'] * (4 + len(hits) + 1) + ['---', '---']) + '|'
    lines = [head, sep]
    for id_ in order:
        r = rows[id_]
        disc = f"{(1 - r['read']/r['prompt'])*100:.0f}%" if r['read'] else '—'
        b = bench.get(id_, {})
        cells = ' | '.join(f"{cost(r,h):.3f}" for h in hits)
        lines.append(f"| `{id_}` | {r['prompt']:.3f} | {r['completion']:.3f} | {r['read'] if r['read'] else '—'} | {disc} | {cells} | {r['ctx']} | {b.get('benchlm','n/a')} | {b.get('aa','n/a')} |")

    text = '\n'.join(lines)
    open(a.out, 'w').write(text)
    print(text)

if __name__ == '__main__':
    main()
