# /// script
# requires-python = ">=3.11"
# dependencies = ["pipecat-ai==1.17.0", "httpx>=0.27,<1", "pillow>=11.1,<14"]
# ///
"""Run one Pipecat turn against a local OpenAI-compatible model.

With a model loaded locally, run:
    uv run --script scripts/try_pipecat_local_turn.py --model MODEL --text "Hello"

Use --audio FILE --stt-model whisper-small --float-port PORT to transcribe
a recording with Float first. Add --image FILE for a single camera frame.
"""

import argparse
import asyncio
import base64
import sys
from io import BytesIO
from pathlib import Path

import httpx
from loguru import logger
from PIL import Image, ImageOps
from pipecat.frames.frames import EndFrame, LLMContextFrame, LLMTextFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.workers.runner import WorkerRunner


class ReplyText(FrameProcessor):
    """Collect only the text Pipecat would pass to a speech synthesizer."""

    def __init__(self):
        super().__init__()
        self.chunks = []

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMTextFrame):
            self.chunks.append(frame.text)
        await self.push_frame(frame, direction)


def image_part(path):
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
        image.thumbnail((1280, 1280))
        output = BytesIO()
        image.save(output, format="JPEG", quality=90)
    data = base64.b64encode(output.getvalue()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}}


async def run_turn(args):
    text = args.text
    if args.audio:
        async with httpx.AsyncClient(trust_env=False, timeout=90) as client:
            with args.audio.open("rb") as recording:
                result = await client.post(
                    f"http://127.0.0.1:{args.float_port}/api/voice/transcribe",
                    files={"file": (args.audio.name, recording)},
                    data={"model": f"local:{args.stt_model.removeprefix('local:')}"},
                )
            result.raise_for_status()
            transcript = result.json()
            if transcript.get("provider") != "local":
                raise ValueError(
                    "The transcription response did not identify a local provider."
                )
            text = transcript.get("text", "")
    if not text or not text.strip():
        raise ValueError(
            "The input has no usable text. Try another recording or prompt."
        )
    content = [{"type": "text", "text": text.strip()}]
    if args.image:
        content.append(image_part(args.image))

    llm = OpenAILLMService(
        api_key="local",
        base_url=f"http://127.0.0.1:{args.model_port}/v1",
        settings=OpenAILLMService.Settings(
            model=args.model, max_tokens=args.max_tokens
        ),
    )
    reply = ReplyText()
    worker = PipelineWorker(Pipeline([llm, reply]))
    errors = []

    @worker.event_handler("on_pipeline_error")
    async def record_error(worker, frame):
        errors.append(frame.error)

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    context = LLMContext(messages=[{"role": "user", "content": content}])
    await worker.queue_frames([LLMContextFrame(context), EndFrame()])
    await asyncio.wait_for(runner.run(), timeout=120)
    if errors:
        raise RuntimeError(str(errors[0]))
    result = "".join(reply.chunks).strip()
    if not result:
        raise RuntimeError("The local model produced no reply text.")
    return result


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--model", required=True, help="Loaded local model identifier")
    parser.add_argument("--model-port", type=int, default=1234)
    parser.add_argument("--max-tokens", type=int, default=96)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--text")
    source.add_argument("--audio", type=Path)
    parser.add_argument(
        "--float-port", type=int, help="Running Float backend for local STT"
    )
    parser.add_argument("--stt-model", help="Installed local ASR model")
    parser.add_argument("--image", type=Path)
    args = parser.parse_args()
    if args.audio and not (args.float_port and args.stt_model):
        parser.error("--audio requires --float-port and --stt-model")
    if args.max_tokens < 1:
        parser.error("--max-tokens must be positive")
    logger.remove()
    logger.add(sys.stderr, level="WARNING")
    try:
        print(asyncio.run(run_turn(args)))
    except (ValueError, OSError, RuntimeError, httpx.HTTPError) as exc:
        parser.exit(1, f"Local Pipecat turn failed: {exc}\n")


if __name__ == "__main__":
    main()
