import sys

print("ready", flush=True)
n = int(sys.stdin.readline())
d = next(d for d in range(2, n) if n % d == 0)
print(d, n // d, flush=True)
