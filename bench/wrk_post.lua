-- Optional wrk cross-check script for POST /v1/urls (new unique vs duplicate dedup).
-- Always sends explicit Content-Length (never chunked Transfer-Encoding).
-- Usage: MODE=new wrk -t4 -c32 -d15s --latency -s bench/wrk_post.lua http://127.0.0.1:3000
--        MODE=dup DUP_BODY_FILE=bench/data/dup_payload.json wrk -t4 -c32 -d15s --latency -s bench/wrk_post.lua http://127.0.0.1:3000

local mode = os.getenv("MODE") or "dup"
local dup_file = os.getenv("DUP_BODY_FILE") or "bench/data/dup_payload.json"
local run_tag = os.getenv("RUN_TAG") or "1"
local seq = 0

local dup_body = '{"defaultFallbackUrl":"https://example.com/item/1"}'
if mode == "dup" then
  local f = io.open(dup_file, "r")
  if f then
    dup_body = f:read("*a"):gsub("^%s+", ""):gsub("%s+$", "")
    f:close()
  end
end

local tid = 0
setup = function(thread)
  tid = tid + 1
  thread:set("tid", tid)
end

request = function()
  if mode == "dup" then
    return wrk.format("POST", "/v1/urls", {
      ["Content-Type"] = "application/json",
      ["Content-Length"] = tostring(#dup_body),
      ["Connection"] = "keep-alive",
    }, dup_body)
  else
    seq = seq + 1
    local body = string.format('{"defaultFallbackUrl":"https://bench.example.com/w/%s/%d/%d"}', run_tag, tid, seq)
    return wrk.format("POST", "/v1/urls", {
      ["Content-Type"] = "application/json",
      ["Content-Length"] = tostring(#body),
      ["Connection"] = "keep-alive",
    }, body)
  end
end
