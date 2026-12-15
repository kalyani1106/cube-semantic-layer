import os
from pathlib import Path
from google import genai
from google.genai import types

key = os.getenv("GEMINI_API_KEY")
if not key:
    raise RuntimeError("Set GEMINI_API_KEY in environment before running this script.")
client = genai.Client(api_key=key)

candidates = ["gemini-flash-latest", "gemini-3.8-flash", "gemini-3.5-flash-lite"]

print("Testing modern Gemini models on free tier...")
for model in candidates:
    try:
        resp = client.models.generate_content(
            model=model,
            contents='Return a valid JSON object with key "status" and value "ready", and key "model" with the model name used.',
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.0,
            ),
        )
        print(f"{model:25s} -> SUCCESS! Output: {resp.text.strip()}")
    except Exception as e:
        print(f"{model:25s} -> FAILED: {type(e).__name__} - {e}")
