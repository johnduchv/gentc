#!/usr/bin/env python
# -*- coding: utf-8 -*-
import json
import sys

# Set UTF-8 encoding for stdout
if sys.platform == "win32":
    import codecs
    sys.stdout = codecs.getwriter("utf-8")(sys.stdout.detach())

with open('out/thangkieuduc18_fixed_distance.json', 'r', encoding='utf-8') as f:
    data = json.load(f)

# Check page 12 blocks in detail
page12_blocks = [b for b in data if b['page'] == 12]
print('Page 12 blocks in detail:')
for i, b in enumerate(page12_blocks):
    if b['type'] == 'heading':
        title = b['title_raw']
        bbox = b.get('bbox', [0,0,0,0])
        print(f'{i+1}. HEADING: {title} (Y: {bbox[1]:.1f}-{bbox[3]:.1f})')
    elif b['type'] == 'text':
        text_preview = b.get('text', '')[:100] + '...' if len(b.get('text', '')) > 100 else b.get('text', '')
        print(f'{i+1}. TEXT: {text_preview}')
    else:
        print(f'{i+1}. {b["type"].upper()}')
