#!/usr/bin/env python3
"""从 JS bundle 中提取 base64 FileDescriptorProto 并还原 .proto 结构。"""
import base64, glob, re, os

def varint(b, i):
    r = s = 0
    while True:
        c = b[i]; i += 1
        r |= (c & 0x7f) << s
        s += 7
        if not c & 0x80:
            return r, i

def parse(b):
    i, out = 0, []
    while i < len(b):
        try:
            k, i = varint(b, i)
        except IndexError:
            break
        f, wt = k >> 3, k & 7
        if wt == 0:
            v, i = varint(b, i)
        elif wt == 2:
            n, i = varint(b, i)
            v = b[i:i+n]; i += n
        elif wt == 5:
            v = b[i:i+4]; i += 4
        elif wt == 1:
            v = b[i:i+8]; i += 8
        else:
            break
        out.append((f, wt, v))
    return out

TYPES = {1:"double",2:"float",3:"int64",4:"uint64",5:"int32",6:"fixed64",7:"fixed32",
         8:"bool",9:"string",10:"group",11:"message",12:"bytes",13:"uint32",14:"enum",
         15:"sfixed32",16:"sfixed64",17:"sint32",18:"sint64"}

def dump_proto(b):
    lines = []
    for f, wt, v in parse(b):
        if f == 1 and wt == 2: lines.append(f"file {v.decode('utf8','replace')}")
        elif f == 2 and wt == 2: lines.append(f"package {v.decode('utf8','replace')}")
        elif f == 4 and wt == 2:
            name = "?"
            fields = []
            for f2, wt2, v2 in parse(v):
                if f2 == 1 and wt2 == 2: name = v2.decode('utf8','replace')
                elif f2 == 2 and wt2 == 2:
                    fn, num, typ, tn = "?", 0, 0, None
                    for f3, wt3, v3 in parse(v2):
                        if f3 == 1 and wt3 == 2: fn = v3.decode('utf8','replace')
                        elif f3 == 3 and wt3 == 0: num = v3
                        elif f3 == 4 and wt3 == 0: typ = v3
                        elif f3 == 5 and wt3 == 2: tn = v3.decode('utf8','replace')
                    fields.append(f"  {num}: {TYPES.get(typ,typ)} {fn}" + (f" ({tn})" if tn else ""))
            lines.append(f"message {name} {{")
            lines += fields
            lines.append("}")
    return "\n".join(lines)

found = 0
for path in glob.glob("state/bundles/*.js"):
    text = open(path, encoding="utf-8", errors="replace").read()
    for m in re.finditer(r'"([A-Za-z0-9+/]{120,}={0,2})"', text):
        s = m.group(1)
        try:
            raw = base64.b64decode(s, validate=True)
        except Exception:
            continue
        if b"proto" not in raw[:400]:
            continue
        dumped = dump_proto(raw)
        if "message" in dumped:
            found += 1
            print(f"\n===== {os.path.basename(path)} @{m.start()}")
            print(dumped)
print("\ndescriptors found:", found)
