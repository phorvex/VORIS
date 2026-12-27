"""Desk-mic cleanup for VORIS: high-pass plus gentle spectral gating for steady fan noise.
Nothing here keeps audio. Flag files in the VORIS folder switch it:
  denoise_ab  -> transcribe raw and cleaned, log both (text only)
  denoise_on  -> use the cleaned audio for the desk mic"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))
DESK_PROMPT = ("Voice commands to a home assistant named VORIS. Names: Phillippi, Carole, Nick, Cody, Jerret, "
               "Isaac, Thomas, Nela, Angel. Things said: show the camera, turn on the lights, how is the server, "
               "what is the weather, read my texts, call Cody.")


def enabled():
    return os.path.exists(os.path.join(HERE, "denoise_on")) or os.getenv("VORIS_DENOISE") == "1"


def ab():
    return os.path.exists(os.path.join(HERE, "denoise_ab"))


def clean(x, sr=16000):
    import numpy as np
    from scipy import signal
    from scipy.ndimage import uniform_filter
    x = np.asarray(x, dtype="float32")
    sos = signal.butter(4, 90, "highpass", fs=sr, output="sos")
    x = signal.sosfilt(sos, x).astype("float32")
    n_fft, hop = 512, 128
    if len(x) < n_fft * 8:
        return x
    _, _, Z = signal.stft(x, fs=sr, nperseg=n_fft, noverlap=n_fft - hop, boundary="zeros")
    P = np.abs(Z) ** 2
    e = P.sum(axis=0)
    k = max(4, int(0.15 * P.shape[1]))
    N = P[:, np.argsort(e)[:k]].mean(axis=1, keepdims=True)
    G = np.sqrt(np.maximum(P - 1.3 * N, 0.0) / np.maximum(P, 1e-12))
    G = uniform_filter(np.maximum(G, 0.2), size=(3, 5))
    _, y = signal.istft(Z * G, fs=sr, nperseg=n_fft, noverlap=n_fft - hop)
    y = y[:len(x)].astype("float32")
    if len(y) < len(x):
        y = np.pad(y, (0, len(x) - len(y)))
    pk = float(np.max(np.abs(y)))
    if pk > 1e-4:
        y = y * min(8.0, 0.7 / pk)
    return np.clip(y, -1.0, 1.0).astype("float32")
