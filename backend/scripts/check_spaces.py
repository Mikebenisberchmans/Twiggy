"""Print the live Gradio schemas and compare them with what the adapter sends. Uses no GPU time."""

from gradio_client import Client

from twiggy.config import get_settings

EXPECTED = {
    "stt_space_id": {"/transcribe": {"audio_path", "style"}},
    "tts_space_id": {
        "/speak_stream": {"text", "lang", "voice", "normalize", "seed", "randomize"},
        "/warmup": set(),
    },
}

settings = get_settings()
failed = False
for attr, endpoints in EXPECTED.items():
    space = getattr(settings, attr)
    client = Client(space, token=settings.hf_token or None, verbose=False)
    client.view_api()
    info = client.view_api(return_format="dict", print_info=False)["named_endpoints"]
    for name, wanted in endpoints.items():
        have = {p.get("parameter_name") for p in info.get(name, {}).get("parameters", [])}
        ok = name in info and wanted <= have
        failed |= not ok
        print(f"{'OK ' if ok else 'BAD'} {space}{name}: needs {sorted(wanted)}, has {sorted(have)}")
raise SystemExit(1 if failed else 0)
