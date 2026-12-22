#!/usr/bin/env python3
"""
Compare a local product export with one from the server, matched by SKU, and split the local file
into two sheets that are safe to import there.

    python scripts/compare_products.py local.csv server.csv [--out DIR]

Writes DIR/new_products.csv (SKUs the server lacks) and DIR/update_products.csv (SKUs it has,
limited to UPDATE_COLUMNS so live values such as stock are left alone).
"""
import argparse
import csv
from pathlib import Path

# Edit to choose what an import is allowed to change on products the server already has.
UPDATE_COLUMNS = ['sku', 'name', 'category', 'brand', 'description', 'short_description', 'specifications']
# Never carried over, even for new products.
DROP_ALWAYS = ['id']


def load(path):
    with open(path, newline='', encoding='utf-8-sig') as fh:
        rows = list(csv.DictReader(fh))
    if rows and 'sku' not in rows[0]:
        raise SystemExit(f'{path}: no "sku" column')
    return {r['sku'].strip(): r for r in rows if r['sku'].strip()}


def write(path, rows, columns):
    with open(path, 'w', newline='', encoding='utf-8-sig') as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('local')
    parser.add_argument('server')
    parser.add_argument('--out', default='var/product_sync')
    args = parser.parse_args()

    local, server = load(args.local), load(args.server)
    new = [local[s] for s in local if s not in server]
    shared = [local[s] for s in local if s in server]
    server_only = [s for s in server if s not in local]

    # Same product under a different SKU would be imported as a duplicate.
    server_names = {server[s].get('name', '').strip().lower(): s for s in server_only}
    clashes = [(r['sku'], server_names[r.get('name', '').strip().lower()], r['name'])
               for r in new if r.get('name', '').strip().lower() in server_names]

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    columns = list(next(iter(local.values()), {}))
    write(out / 'new_products.csv', new, [c for c in columns if c not in DROP_ALWAYS])
    write(out / 'update_products.csv', shared, [c for c in UPDATE_COLUMNS if c in columns])

    print(f'In both (will update):      {len(shared)}')
    print(f'Only local (will create):   {len(new)}')
    print(f'Only on server (untouched): {len(server_only)}')
    print(f'Same name, different SKU:   {len(clashes)}')
    for local_sku, server_sku, name in clashes:
        print(f'    {name}: local {local_sku}  server {server_sku}')
    if clashes:
        print('Fix these SKUs and re-run before importing, or they will be duplicated.')
    print(f'Sheets written to {out}/')


if __name__ == '__main__':
    main()
