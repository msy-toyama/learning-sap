"""Create static pronunciation clips for one English voice and one corpus shard."""
import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

import lameenc
import numpy as np
import onnxruntime
from piper_tts import PiperVoice
from piper_tts.config import PiperConfig

MODEL_ROOT = 'https://huggingface.co/rhasspy/piper-voices/resolve/7e394cbe8861b97c4b4bccbae60f2ce57dcd916f/en'
VOICES = {
    'us-f': ('en_US/kristin', '5849957f929cbf720c258f8458692d6103fff2f0e3d3b19c8259474bb06a18d4',
             '5681426d4aead22195de70531eeeeddb46493cfaffc5764b2ea3db73428b651c'),
    'us-m': ('en_US/john', '789c6c875726e627ddee93d51d8727859abe9c091c3d141591f4b83c2072e988',
             'af60f177b6b550f3d7a302720c0fb89e7f94a82b5dca464775ef63b1c69ba09a'),
    'uk-f': ('en_GB/cori', '2e0a55e140de672aa19b182602b407607bd2e6c35fc6020c0b1516053c02e995',
             '7204f5ead17759278419129290e51ebb414f09f7ac6cd0e567532592956bbbac'),
    'uk-m': ('en_GB/northern_english_male', '41199d55776c142c151e018cf77bea80ca5f01b7b834f81cd781df5b751bf2fb',
             '0159d481609238e47e31114496d004b86d7b49d1f95a81adfb6e5ff758d99013'),
}
# Keep the wording intact while distinguishing SAP/finance abbreviations from ordinary English.
SPOKEN_AS = {
    'S/4HANA': 'ess four hah-nuh', 'HANA': 'hah-nuh', 'SAP': 'ess ay pee',
    'Fiori': 'fee-OR-ee', 'ABAP': 'AY-bap', 'ACDOCA': 'ay see DOH-kuh',
    'IDoc': 'eye dock', 'IDocs': 'eye docks', 'BAdI': 'bah-dee',
    'FI/CO': 'eff eye, see oh', 'FI': 'eff eye', 'CO': 'see oh',
    'GR/IR': 'gee ar, eye ar', 'P&L': 'pee and ell', 'G/L': 'gee ell',
    'SG&A': 'ess gee and ay', 'P2P': 'pee to pee', 'O2C': 'oh to see',
    'R2R': 'ar to ar', 'B2B': 'bee to bee', '3PL': 'three pee ell',
    'COGS': 'cogs', 'COGM': 'see oh gee em', 'IT': 'eye tee', 'US': 'you ess',
    'WIP': 'whip', 'FX': 'eff ex', 'KPI': 'kay pee eye', 'KPIs': 'kay pee eyes',
    'DSO': 'dee ess oh', 'DPO': 'dee pee oh', 'DIO': 'dee eye oh',
    'UAT': 'you ay tee', 'SOX': 'socks', 'IFRS': 'eye eff ar ess',
    'MIGO': 'mee-go', 'MIRO': 'mee-ro',
}
ABBREVIATIONS = re.compile(r'(?<!\w)(?:' + '|'.join(map(re.escape, SPOKEN_AS)) + r')(?!\w)')


def verified_file(destination, url, expected_sha):
    if not destination.exists():
        temporary = destination.with_name(destination.name + '.download')
        subprocess.run(['curl', '--fail', '--silent', '--show-error', '--location', '--retry', '3',
                        '--connect-timeout', '15', '--max-time', '180', url, '-o', str(temporary)], check=True)
        temporary.replace(destination)
    with destination.open('rb') as source:
        actual = hashlib.file_digest(source, 'sha256').hexdigest()
    if actual != expected_sha:
        raise ValueError(f'Unexpected SHA-256: {destination}')
    return destination


def make_audio(voice, text):
    spoken = ABBREVIATIONS.sub(lambda match: SPOKEN_AS[match[0]], text)
    spoken = spoken.replace(' / ', ' or ').replace(' & ', ' and ').replace('…', '...')
    # Insert punctuation between email paragraphs so the generated voice pauses naturally.
    spoken = re.sub(r'(?<![.!?,:;])\n+', '. ', spoken).replace('\n', ' ')
    rate = voice.config.sample_rate
    chunks = [chunk.audio_float_array for chunk in voice.synthesize(spoken)]
    pause = np.zeros(round(rate * 0.12), dtype=np.float32)
    samples = np.concatenate([np.concatenate((chunk, pause)) for chunk in chunks]) if chunks else np.array([])
    peak = float(np.max(np.abs(samples), initial=0))
    if len(samples) < rate * 0.1 or not np.isfinite(peak) or peak < 0.007:
        raise ValueError(f'No speech was generated for {text!r}')
    samples = samples * min(1.8, 0.86 / peak)
    pcm = (samples * 32767).astype('<i2').tobytes()
    encoder = lameenc.Encoder()
    encoder.set_in_sample_rate(rate)
    encoder.set_channels(1)
    encoder.set_bit_rate(32)
    encoder.set_quality(2)
    return bytes(encoder.encode(pcm) + encoder.flush())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('corpus', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('model_dir', type=Path)
    parser.add_argument('profile', choices=VOICES)
    parser.add_argument('--shard', type=int, default=0)
    parser.add_argument('--shards', type=int, default=1)
    parser.add_argument('--threads', type=int, default=2)
    args = parser.parse_args()
    if not 0 <= args.shard < args.shards:
        parser.error('shard must be less than the number of shards')
    output = args.output / args.profile
    output.mkdir(parents=True, exist_ok=True)
    entries = json.loads(args.corpus.read_text(encoding='utf-8'))[args.shard::args.shards]
    pending = [entry for entry in entries if not (output / f'{entry["id"]}.mp3').exists()]
    if not pending:
        print(f'{args.profile}: {len(entries)} cached clips')
        return

    args.model_dir.mkdir(parents=True, exist_ok=True)
    model_name, model_sha, config_sha = VOICES[args.profile]
    name = model_name.replace('/', '-') + '-medium.onnx'
    model_url = f'{MODEL_ROOT}/{model_name}/medium/{name}'
    model = verified_file(args.model_dir / name, model_url + '?download=true', model_sha)
    config = verified_file(args.model_dir / f'{name}.json', model_url + '.json', config_sha)
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = args.threads
    options.inter_op_num_threads = 1
    session = onnxruntime.InferenceSession(str(model), options, providers=['CPUExecutionProvider'])
    voice = PiperVoice(session=session, config=PiperConfig.from_dict(json.loads(config.read_text(encoding='utf-8'))))
    for index, entry in enumerate(pending, start=1):
        destination = output / f'{entry["id"]}.mp3'
        temporary = destination.with_suffix('.part')
        temporary.write_bytes(make_audio(voice, entry['text']))
        temporary.replace(destination)
        if index % 100 == 0 or index == len(pending):
            print(f'{args.profile}: rendered {index}/{len(pending)}', flush=True)


if __name__ == '__main__':
    main()
