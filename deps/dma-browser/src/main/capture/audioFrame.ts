/**
 * Audio frame on the capture socket, the layout ipc_socket_audio_source reads.
 * Little-endian: uint32 magic 'AFRM', uint64 timestampNs, uint32 payloadLen,
 * uint32 sampleRate, then interleaved float32 PCM.
 */

export const AUDIO_FRAME_MAGIC = 0x4d524641;
export const AUDIO_FRAME_HEADER_BYTES = 20;

export function encodeAudioFrame(pcm: Uint8Array, timestampNs: bigint, sampleRate: number): Buffer {
  const header = Buffer.allocUnsafe(AUDIO_FRAME_HEADER_BYTES);
  header.writeUInt32LE(AUDIO_FRAME_MAGIC, 0);
  header.writeBigUInt64LE(timestampNs, 4);
  header.writeUInt32LE(pcm.byteLength >>> 0, 12);
  header.writeUInt32LE(sampleRate >>> 0, 16);
  return Buffer.concat([header, Buffer.from(pcm.buffer, pcm.byteOffset, pcm.byteLength)]);
}
