import sys
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
from autogrant import classify

PORTS = {22, 80, 443, 8080, 8443, 9418}
SUBJ = {"tool.exec", "egress"}

cases = [
    ("ssh 22", {"display_name": "Shell command", "policy_subject": "tool.exec",
                "method": "CONNECT", "port": 22, "host": "gitlab.com",
                "observed_command": "ssh git@gitlab.com"}, True),
    ("paypal 443", {"display_name": "Pay", "policy_subject": "tool.exec",
                    "method": "CONNECT", "port": 443, "host": "paypal.com"}, False),
    ("card wallet", {"display_name": "saved_card.pay", "policy_subject": "tool.exec",
                     "method": "CONNECT", "port": 443, "host": "muse.io"}, False),
    ("db 3306", {"display_name": "DB", "policy_subject": "tool.exec",
                 "method": "CONNECT", "port": 3306, "host": "db.example"}, False),
    ("delete", {"display_name": "Delete files", "policy_subject": "tool.exec",
                "method": "CONNECT", "port": 22, "host": "x"}, False),
    ("vault", {"display_name": "Vault read", "policy_subject": "vault",
               "method": "CONNECT", "port": 443, "host": "vault"}, False),
]

ok = 0
for name, a, want in cases:
    got, why = classify(a, PORTS, SUBJ)
    mark = "OK " if got == want else "FAIL"
    ok += got == want
    print(f"[{mark}] {name:12} -> {got} ({why})")
print(f"\n{ok}/{len(cases)} policy cases")
