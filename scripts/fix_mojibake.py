"""Fix mojibake Czech characters in interface_http.py.

The file was saved with UTF-8 but some strings were double-encoded:
original UTF-8 bytes were misread as Windows-1252 then re-saved as UTF-8.
We reverse this by replacing known garbled Unicode sequences with correct chars.
"""
import sys

file = r'f:\_PhotoFrame\picframe\src\interface_http.py'

with open(file, encoding='utf-8-sig') as f:
    text = f.read()

original_len = len(text)

# Each tuple: (garbled Unicode string, correct Unicode string)
# Derived by: original_utf8_bytes -> misread_as_cp1252 -> re-saved_as_utf8
# Reverse: garbled chars -> encode_as_cp1252 -> bytes -> decode_as_utf8
replacements = [
    # Special symbols
    ('\u00e2\u2020\u2019', '->'),           # â†' (→ misread)
    ('\u00e2\u20ac\u201c', '\u2013'),        # â€" (en-dash –)
    ('\u00e2\u0152\u201a', '\u2302'),        # âŒ‚ (⌂ house symbol)
    # Czech characters: two-byte UTF-8 sequences misread as cp1252 pairs
    ('\u00c5\u00be', '\u017e'),             # Å¾ -> ž
    ('\u00c4\u203a', '\u011b'),             # Ä› -> ě
    ('\u00c5\u00a1', '\u0161'),             # Å¡ -> š
    ('\u00c5\u2122', '\u0159'),             # Å™ -> ř
    ('\u00c5\u00a5', '\u0165'),             # Å¥ -> ť
    ('\u00c5\u02c6', '\u0148'),             # Åˆ -> ň
    ('\u00c3\u0161', '\u00da'),             # Ãš -> Ú  (cp1252 0x9A = š, but here = Ú)
    ('\u00c3\u00a1', '\u00e1'),             # Ã¡ -> á
    ('\u00c3\u00ad', '\u00ed'),             # Ã­ -> í  (0xAD soft hyphen)
    ('\u00c3\u00a9', '\u00e9'),             # Ã© -> é
    ('\u00c3\u00bd', '\u00fd'),             # Ã½ -> ý
    ('\u00c4\x8d', '\u010d'),               # Ä + ctrl-8D -> č
    ('\u00c3\u00a7', '\u010d'),             # fallback for č if encoded differently
]

total_replaced = 0
for old, new in replacements:
    count = text.count(old)
    if count > 0:
        print(f'  {repr(old)} -> {repr(new)} : {count} occurrence(s)')
        text = text.replace(old, new)
        total_replaced += count

print(f'\nTotal replacements: {total_replaced}')
print(f'Length change: {original_len} -> {len(text)}')

with open(file, 'w', encoding='utf-8-sig') as f:
    f.write(text)

print('File saved.')
