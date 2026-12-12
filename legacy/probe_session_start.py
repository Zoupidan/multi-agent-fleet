import glob, re, os
for f in glob.glob(r"D:\Box\muse jiabrake\state\bundles\*.js"):
    b = open(f, encoding="utf-8", errors="replace").read()
    i = b.find("/api/session/start")
    if i < 0:
        continue
    print("==", os.path.basename(f))
    print(re.sub(r"[^\x20-\x7e]+", " ", b[max(0, i-900): i+900])[:1800])
    print()
