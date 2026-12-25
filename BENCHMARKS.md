# Ornith 1.5 9B on Windows

Reference system with a Ryzen 7 5800X3D, GTX 1660 SUPER 6 GB, 32 GB RAM and Ollama 0.40.26. The comparison used isolated loopback servers with Flash Attention, one parallel request, one loaded model and the 16K alias. The daily server had an effective f16 cache.

| Cache | Three generation rates in tokens/s | Median | KV size | GPU layers | Peak system RAM | Peak GPU memory |
|---|---|---:|---:|---:|---:|---:|
| f16 | 9.43, 9.38, 9.30 | 9.38 | 512 MiB | 16/33 | 24,208 MiB | 5,628 MiB |
| q8_0 | 4.02, 10.51, 10.52 | 10.51 | 272 MiB | 17/33 | 24,513 MiB | 5,686 MiB |

The q8_0 cache was 47% smaller. Its first sample was slower, and the two later samples were faster. Automatic placement moved one more layer to the GPU. Peak readings include other applications. These short tasks cannot establish long-context accuracy or isolate the cache's effect on speed.

## Reproduction

Use an idle test machine. For each cache, start an isolated Ollama instance on an unused loopback port with process-local `OLLAMA_KV_CACHE_TYPE`, `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_NUM_PARALLEL=1` and `OLLAMA_MAX_LOADED_MODELS=1`. Confirm the cache and layer count in the server output. Avoid running a second inference workload at the same time.

Send three sequential requests to `/api/generate` using `ornith-local:9b`, `stream=false`, `think=false`, seed 42 and `num_predict=48`. Substitute 1, 2 and 3 for N.

> Sample N. Write a Python function named count_even that returns the number of even integers in a list. Return only code.

Compute generation rate as `eval_count * 1e9 / eval_duration`. All six answers used the correct even-number predicate. This was a manual code check. Stop the test server when finished. Report first-run and later rates separately.
