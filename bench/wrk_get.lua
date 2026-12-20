-- Optional wrk cross-check script for GET scenarios (hot_302, hot_html, cold_miss, invalid_404, scan_404_mixed).
-- Usage: KEYS_FILE=bench/data/hot_direct_keys.txt MODE=zipf wrk -t4 -c64 -d15s --latency -s bench/wrk_get.lua http://127.0.0.1:3000

local keys = {}
local keys_file = os.getenv("KEYS_FILE") or "bench/data/hot_direct_keys.txt"
local mode = os.getenv("MODE") or "uniform"
local idx = 0

local f = assert(io.open(keys_file, "r"))
for line in f:lines() do
  if #line > 0 then
    keys[#keys + 1] = line
  end
end
f:close()

-- Build simple Zipfian α=1.1 CDF over up to 10,000 hot keys
local cdf = {}
local cdf_n = math.min(#keys, 10000)
local acc = 0.0
for i = 1, cdf_n do
  acc = acc + 1.0 / (i ^ 1.1)
  cdf[i] = acc
end
for i = 1, cdf_n do
  cdf[i] = cdf[i] / acc
end

local function sample_zipf()
  local u = math.random()
  local lo, hi = 1, cdf_n
  while lo < hi do
    local mid = math.floor((lo + hi) / 2)
    if cdf[mid] < u then lo = mid + 1 else hi = mid end
  end
  return lo
end

request = function()
  local key
  if mode == "zipf" then
    key = keys[sample_zipf()]
  elseif mode == "seq" then
    idx = (idx % #keys) + 1
    key = keys[idx]
  else
    key = keys[math.random(1, #keys)]
  end
  return wrk.format("GET", "/" .. key, { ["Connection"] = "keep-alive" })
end
