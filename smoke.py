import os
from hindsight_client import Hindsight

for line in open(".env", encoding="utf-8"):
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

c = Hindsight(base_url=os.environ["HINDSIGHT_BASE_URL"], api_key=os.environ["HINDSIGHT_API_KEY"])
c.retain(bank_id="smoke-test", content="ABC Suppliers invoice amount was corrected to INR 25,000 by the finance team.")
r = c.recall(bank_id="smoke-test", query="What happened with ABC Suppliers?")
print([x.text for x in r.results])
