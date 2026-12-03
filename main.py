from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.responses import Response, StreamingResponse
from openai import OpenAI
import hashlib
import os
import time

from quiniela.interprete import interpretar_sueno, construir_respuesta_hablada

app = FastAPI()

client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))

STT_MODEL = "gpt-4o-mini-transcribe"
TTS_MODEL = "gpt-4o-mini-tts"
TTS_VOICE = "shimmer"
# Quién habla. En inglés porque el modelo lo sigue mejor; igual habla en castellano.
TTS_INSTRUCCIONES = """\
Voice Affect: A very old Argentine grandmother, about eighty-five. Her voice is thin, frail and breathy, with a gentle tremble (a slight quaver) on long vowels, and it cracks a little on higher notes. Low energy, as if speaking from an armchair.

Accent: Porteño Rioplatense Spanish from Buenos Aires: "ll" and "y" sound like a soft "sh" ("shuvia", "sho"), with the sing-song Italian-like melody of an old woman from the barrio.

Tone: Tender and a bit mischievous, like a nona sharing a quiniela secret with her grandchild. Never mystical, never formal.

Pacing: Slow. She takes small breaths between phrases, sometimes lets out a soft sigh or a little "ay" while she remembers.

Pauses: A short pause before each number, and a longer one before the final play.

Pronunciation: Even though her voice is weak, every number comes out slow and clear, never mumbled."""
# Cambia si cambia la voz: la Pi vuelve a bajar las reacciones aunque el texto sea el mismo
VOZ_ID = hashlib.sha1(f"{TTS_MODEL}|{TTS_VOICE}|{TTS_INSTRUCCIONES}".encode()).hexdigest()[:8]

# Lo que dice la abuela apenas soltás el botón, mientras el backend trabaja.
# La Pi las baja una vez y las guarda; si cambiás un texto, la baja de nuevo.
# Cortas: la respuesta espera a que termine la frase.
REACCIONES = [
    "A ver... dejame pensar.",
    "Mmm, esperá que me acuerdo.",
    "Ay, a ver, a ver...",
    "Dejame ver, tesoro...",
]
_audio_reacciones: dict[int, bytes] = {}

# Formatos de /voice. pcm es lo que la Pi puede mandar directo a aplay
# mientras llega (24 kHz, 16 bits, mono); mp3 queda para clientes viejos.
FORMATOS = {"mp3": "audio/mpeg", "pcm": "audio/pcm"}


@app.get("/")
def health():
    return {"status": "ok"}


@app.get("/reacciones")
def reacciones():
    return {"reacciones": [{"id": i, "texto": t, "voz": VOZ_ID} for i, t in enumerate(REACCIONES)]}


@app.get("/reacciones/{i}")
def reaccion(i: int):
    if not 0 <= i < len(REACCIONES):
        raise HTTPException(status_code=404)
    if i not in _audio_reacciones:
        _audio_reacciones[i] = client.audio.speech.create(
            model=TTS_MODEL,
            voice=TTS_VOICE,
            instructions=TTS_INSTRUCCIONES,
            input=REACCIONES[i],
            response_format="pcm",
        ).content
    return Response(_audio_reacciones[i], media_type="audio/pcm")


@app.post("/voice")
async def voice(audio: UploadFile = File(...), formato: str = "mp3"):
    if formato not in FORMATOS:
        raise HTTPException(status_code=422, detail=f"formato tiene que ser uno de {list(FORMATOS)}")
    t_start = time.time()

    # 1. STT
    audio_bytes = await audio.read()
    t_stt_start = time.time()
    transcription = client.audio.transcriptions.create(
        model=STT_MODEL,
        file=("audio.wav", audio_bytes, "audio/wav"),
        language="es",
    )
    t_stt = time.time() - t_stt_start
    sueno = transcription.text
    print(f"\n⏱️  STT ({STT_MODEL}): {t_stt:.2f}s")
    print(f"🌙 Sueño: {sueno}")

    # 2. LLM
    t_llm_start = time.time()
    resultado = interpretar_sueno(sueno, client)
    t_llm = time.time() - t_llm_start
    print(f"⏱️  LLM (gpt-4o-mini): {t_llm:.2f}s")
    print(f"🎯 Símbolos: {resultado['simbolos']} → {resultado['numeros']}")
    print(f"🎲 Jugada: {resultado['jugada']}")

    # 3. TTS streaming
    respuesta_texto = construir_respuesta_hablada(resultado)
    t_tts_start = time.time()

    def stream_audio():
        state = {"first_chunk_time": None}
        with client.audio.speech.with_streaming_response.create(
            model=TTS_MODEL,
            voice=TTS_VOICE,
            instructions=TTS_INSTRUCCIONES,
            input=respuesta_texto,
            response_format=formato,
        ) as response:
            for chunk in response.iter_bytes(chunk_size=4096):
                if state["first_chunk_time"] is None:
                    state["first_chunk_time"] = time.time() - t_tts_start
                    print(f"⏱️  TTS primer chunk: {state['first_chunk_time']:.2f}s")
                    print(f"⏱️  TOTAL hasta primer chunk: {time.time() - t_start:.2f}s")
                yield chunk
        print(f"⏱️  TTS streaming completo: {time.time() - t_tts_start:.2f}s")

    return StreamingResponse(
        stream_audio(),
        media_type=FORMATOS[formato],
    )
