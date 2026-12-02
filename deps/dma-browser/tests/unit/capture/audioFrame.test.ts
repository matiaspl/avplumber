import { describe, expect, it } from 'vitest';
import { AUDIO_FRAME_HEADER_BYTES, AUDIO_FRAME_MAGIC, encodeAudioFrame } from '../../../src/main/capture/audioFrame';

describe('encodeAudioFrame', () => {
  it('writes the AFRM header ipc_socket_audio_source reads, then the PCM', () => {
    const pcm = new Uint8Array([1, 2, 3, 4]);
    const frame = encodeAudioFrame(pcm, 123n, 48000);
    expect(frame.length).toBe(AUDIO_FRAME_HEADER_BYTES + pcm.byteLength);
    expect(frame.readUInt32LE(0)).toBe(AUDIO_FRAME_MAGIC);
    expect(frame.readBigUInt64LE(4)).toBe(123n);
    expect(frame.readUInt32LE(12)).toBe(4);
    expect(frame.readUInt32LE(16)).toBe(48000);
    expect(Array.from(frame.subarray(20))).toEqual([1, 2, 3, 4]);
  });
});
