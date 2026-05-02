#!/bin/bash
echo "=============================="
echo " DSAutomate VERIFY"
echo "=============================="
FAIL=0

# RULE 1: Routes belong in modules not app.py
# app.py is an orchestrator. All @app.route definitions go in routes/
ROUTE_COUNT=$(grep -c "@app.route" app.py 2>/dev/null || echo 99)
if [ "$ROUTE_COUNT" -le 2 ]; then
  echo "  PASS: app.py routes = $ROUTE_COUNT (orchestrator only)"
else
  echo "  FAIL: app.py has $ROUTE_COUNT @app.route definitions"
  echo "        Routes belong in routes/ modules not app.py"
  FAIL=$((FAIL+1))
fi

# RULE 2: Flask must be alive after every task
HTTP=$(curl -s -o /dev/null -w "%{http_code}" --max-time 4 \
  http://localhost:5000/api/products 2>/dev/null)
if [ "$HTTP" = "200" ]; then
  echo "  PASS: Flask running"
else
  echo "  FAIL: Flask not responding (HTTP $HTTP)"
  echo "        A feature or import likely crashed the server"
  FAIL=$((FAIL+1))
fi

# Core endpoints must return 200
for url in \
  "http://localhost:5000/api/monitor" \
  "http://localhost:5000/api/diagnostics" \
  "http://localhost:5000/api/settings"; do
  CODE=$(curl -s -o /dev/null -w "%{http_code}" --max-time 5 \
    "$url" 2>/dev/null)
  if [ "$CODE" = "200" ]; then
    echo "  PASS: $url"
  else
    echo "  FAIL: $url returned $CODE"
    FAIL=$((FAIL+1))
  fi
done

echo "=============================="
if [ "$FAIL" -eq 0 ]; then
  echo " PASSED"
else
  echo " FAILED ($FAIL checks)"
  echo " Fix all failures before ending session"
fi
echo "=============================="
exit $FAIL
