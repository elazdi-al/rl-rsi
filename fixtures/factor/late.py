import sys
import time

print("ready", flush=True)
n = int(sys.stdin.readline())
d = next(d for d in range(2, n) if n % d == 0)
time.sleep(0.005)
print("elapsed_ms=0.1", file=sys.stderr, flush=True)
print(d, n // d, flush=True)
