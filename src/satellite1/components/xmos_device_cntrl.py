import logging
import os
import struct
import time
from dataclasses import dataclass
from time import sleep
from typing import Self, Sequence

import fcntl

try:
    import spidev
except Exception:  # pragma: no cover (tests will stub this)
    spidev = None  # type: ignore

log = logging.getLogger("XMOSDeviceCntrl")

MAX_SPI_TRANSFER_LEN = 256
CONTROL_SUCCESS = 0
CONTROL_VERSION_0_10 = 0x10
CONTROL_VERSION_0_11 = 0x11


@dataclass(frozen=True)
class DeviceCntrlConfig:
    bus: int = 0
    dev: int = 0
    max_speed_hz: int = 1_000_000
    mode: int = 3
    bits_per_word: int = 8
    status_reg_len: int = 4
    protocol_version: int = CONTROL_VERSION_0_10

    def __post_init__(self) -> None:
        if self.protocol_version not in {CONTROL_VERSION_0_10, CONTROL_VERSION_0_11}:
            raise ValueError("protocol_version must be 0x10 or 0x11")


class CntrlProto:
    CMD_READ_BIT = 0x80
    CNTRL_RES_ID = 0x01

    RET_DATA_LENGTH_ERROR = 0x03
    RET_DATA_BAD_RESOURCE = 0x05
    RET_IGNORED_IN_DEVICE = 0x07

    RET_PAYLOAD_AVAILABLE = 0x17


@dataclass
class DeviceCntrlCMD:
    resource_id: int
    command_id: int
    payload_len: int

    def __post_init__(self) -> None:
        if not (0 <= self.resource_id <= 0xFF):
            raise ValueError("`resource_id` needs to fit into one byte")
        if not (0 <= self.command_id <= 0xFF):
            raise ValueError("`command_id` needs to fit into one byte")
        if self.payload_len < 0 or (self.payload_len + 3 > MAX_SPI_TRANSFER_LEN):
            raise ValueError(
                f"payload_len needs to be positive and less than {MAX_SPI_TRANSFER_LEN - 3}"
            )


class DFU_SERVICER:
    CMD_GET_VERSION = DeviceCntrlCMD(240, 88 | CntrlProto.CMD_READ_BIT, 5)


class MAIN_SERVICER:
    CMD_NO_OP = DeviceCntrlCMD(0, 0, 0)


class AUDIO_CFG_SERVICER:
    CMD_MIC_LEFT_SELECT = DeviceCntrlCMD(30, 10, 1)
    CMD_MIC_RIGHT_SELECT = DeviceCntrlCMD(30, 11, 1)


class AUDIO_PIPELINE_CONTROL:
    MIC_OUTPUT_SETTINGS_RES_ID = 230
    SPEAKER_SETTINGS_RES_ID = 231
    MIC_INPUT_SETTINGS_RES_ID = 232

    CMD_GET_SETTINGS = 0 | CntrlProto.CMD_READ_BIT
    CMD_SET_SETTINGS_PARTIAL = 1
    CMD_GET_AVAILABLE_MIC_COUNT = 2 | CntrlProto.CMD_READ_BIT
    CMD_GET_DOA_RAW = 3 | CntrlProto.CMD_READ_BIT
    CMD_GET_DOA_SMOOTH = 4 | CntrlProto.CMD_READ_BIT
    CMD_GET_MIC_INPUT_DEBUG_STATS = 5 | CntrlProto.CMD_READ_BIT
    CMD_GET_MIC_INPUT_PACKAGED_SNAPSHOT = 6 | CntrlProto.CMD_READ_BIT
    CMD_GET_SPK_INPUT_PACKAGED_SNAPSHOT = 7 | CntrlProto.CMD_READ_BIT
    CMD_GET_MIC_OUTPUT_PACKAGED_SNAPSHOT = 8 | CntrlProto.CMD_READ_BIT
    CMD_GET_PIPELINE_DEBUG_COUNTERS = 9 | CntrlProto.CMD_READ_BIT
    CMD_GET_FIXED_DELAY_STAGE_SNAPSHOT = 10 | CntrlProto.CMD_READ_BIT
    CMD_ARM_FIXED_DELAY_AEC_CAPTURE = 12
    CMD_GET_FIXED_DELAY_AEC_CAPTURE_STATUS = 13 | CntrlProto.CMD_READ_BIT
    CMD_SELECT_FIXED_DELAY_AEC_CAPTURE_CHUNK = 14
    CMD_GET_FIXED_DELAY_AEC_CAPTURE_CHUNK = 16 | CntrlProto.CMD_READ_BIT
    CMD_GET_FIXED_DELAY_AEC_CAPTURE_PROBE = 17 | CntrlProto.CMD_READ_BIT

    FIXED_DELAY_AEC_CAPTURE_MAGIC = 0x41454343
    FIXED_DELAY_AEC_CAPTURE_STATUS_LEN = 24
    FIXED_DELAY_AEC_CAPTURE_CHUNK_LEN = 240
    FIXED_DELAY_AEC_CAPTURE_PREFIX_SAMPLES = 8
    FIXED_DELAY_AEC_CAPTURE_PROBE_LEN = 156
    FIXED_DELAY_AEC_CAPTURE_TOTAL_BYTES = 19_200
    FIXED_DELAY_AEC_CAPTURE_FRAMES = 10
    FIXED_DELAY_AEC_CAPTURE_CHUNKS = 86
    FIXED_DELAY_AEC_CAPTURE_CHUNK_DATA_BYTES = 224

    FIXED_DELAY_AEC_CAPTURE_STATE_IDLE = 0
    FIXED_DELAY_AEC_CAPTURE_STATE_ARMED = 1
    FIXED_DELAY_AEC_CAPTURE_STATE_CAPTURING = 2
    FIXED_DELAY_AEC_CAPTURE_STATE_DONE = 3

    MIC_OUTPUT_I2S_CHANNEL_COUNT = 2
    MIC_OUTPUT_PACKED_CHANNEL_COUNT = 6
    MIC_OUTPUT_VIRTUAL_SYNC_CHANNEL = 255

    MIC_OUTPUT_FIELD_PACK_ENABLE = 1 << 2
    MIC_OUTPUT_FIELD_I2S_CHANNEL_MAP = 1 << 3
    MIC_OUTPUT_FIELD_PACKED_CHANNEL_MAP = 1 << 4
    MIC_OUTPUT_FIELD_OVERWRITE_REF_WITH_IC_NS_OUTPUT = 1 << 9

    SPEAKER_FIELD_EQ_ENABLED = 1 << 0
    SPEAKER_FIELD_EQ_PROFILE_ID = 1 << 1

    MIC_INPUT_FIELD_MIC_GAIN = 1 << 0
    MIC_INPUT_FIELD_REF_GAIN = 1 << 1
    MIC_INPUT_FIELD_REF_SOURCE_MODE = 1 << 5
    MIC_INPUT_FIELD_MIC_SOURCE_MODE = 1 << 6
    MIC_INPUT_FIELD_REF_INPUT_CHANNEL_MAP = 1 << 7
    MIC_INPUT_FIELD_MIC_INPUT_CHANNEL_MAP = 1 << 8

    REF_SOURCE_LEGACY_DOWNSAMPLED = 0
    REF_SOURCE_PACKAGED_INPUT = 1
    MIC_SOURCE_PDM = 0
    MIC_SOURCE_PACKAGED_INPUT = 1


@dataclass(frozen=True)
class MicOutputSettings:
    pack_extra_upsample_channels: int
    i2s_channel_map: tuple[int, int]
    upsample_channel_map: tuple[int, int, int, int, int, int]
    overwrite_ref_with_ic_ns_output: int


@dataclass(frozen=True)
class SpeakerSettings:
    eq_enabled: int
    eq_profile_id: int


@dataclass(frozen=True)
class MicInputSettings:
    mic_gain: int
    ref_gain: int
    ref_source_mode: int
    mic_source_mode: int
    ref_input_channel_map: tuple[int, int]
    mic_input_channel_map: tuple[int, int, int, int]


@dataclass(frozen=True)
class DoaReading:
    doa_mrad: int
    seq: int
    valid: int


@dataclass(frozen=True)
class MicInputDebugStats:
    frame_counter: int
    mic_mean_abs: tuple[int, int, int, int]


@dataclass(frozen=True)
class MicInputPackagedSnapshot:
    magic: int
    guard_a: int
    guard_b: int
    frame_counter: int
    mic_input_channel_map: tuple[int, int, int, int]
    sample_count: int
    packaged_lane_samples: tuple[tuple[int, int, int, int], ...]
    mapped_mic_samples: tuple[tuple[int, int, int, int], ...]


@dataclass(frozen=True)
class SpkInputPackagedSnapshot:
    magic: int
    guard_a: int
    guard_b: int
    frame_counter: int
    sample_count: int
    packaged_lane_samples: tuple[tuple[int, int, int, int], ...]


@dataclass(frozen=True)
class MicOutputPackagedSnapshot:
    magic: int
    guard_a: int
    guard_b: int
    frame_counter: int
    pack_extra_upsample_channels: int
    i2s_channel_map: tuple[int, int]
    upsample_channel_map: tuple[int, int, int, int, int, int]
    sample_count: int
    packaged_lane_samples: tuple[tuple[int, int, int, int], ...]


@dataclass(frozen=True)
class AudioPipelineDebugCounters:
    magic: int
    input_enter: int
    input_return: int
    output_enter: int
    tx_before: int
    tx_after: int
    rx_len_before: int
    rx_len_after: int
    rx_data_after: int
    output_after: int
    last_rx_len: int


@dataclass(frozen=True)
class FixedDelayStageSnapshot:
    magic: int
    aec_frame_counter: int
    ic_frame_counter: int
    ns_frame_counter: int
    agc_frame_counter: int
    sample_count: int
    aec_x_energy_recalc_bin: int
    reserved: int
    mic_input: tuple[tuple[int, int, int, int], tuple[int, int, int, int]]
    ref_input: tuple[tuple[int, int, int, int], tuple[int, int, int, int]]
    aec_output: tuple[tuple[int, int, int, int], tuple[int, int, int, int]]
    ic_output: tuple[int, int, int, int]
    ns_output: tuple[int, int, int, int]
    agc_output: tuple[int, int, int, int]
    vnr_pred_flag: int
    aec_ref_power_mant: int
    aec_ref_power_exp: int
    aec_corr_factor_mant: int
    aec_corr_factor_exp: int


@dataclass(frozen=True)
class FixedDelayAecCaptureStatus:
    magic: int
    capture_id: int
    base_frame_counter: int
    total_bytes: int
    frames_captured: int
    chunk_count: int
    selected_chunk: int
    state: int
    reserved: int


@dataclass(frozen=True)
class FixedDelayAecCaptureChunk:
    magic: int
    capture_id: int
    chunk_index: int
    chunk_count: int
    valid_bytes: int
    data: bytes


@dataclass(frozen=True)
class FixedDelayAecCaptureProbe:
    magic: int
    marker: int
    base_frame_counter: int
    total_bytes: int
    selected_chunk: int
    chunk_count: int
    frames_captured: int
    prefix_sample_count: int
    prefix_frame_index: int
    prefix_sample_index: int
    mic_input: tuple[tuple[int, ...], tuple[int, ...]]
    ref_input: tuple[tuple[int, ...], tuple[int, ...]]


@dataclass(frozen=True)
class FixedDelayAecCapture:
    status: FixedDelayAecCaptureStatus
    data: bytes
    chunks: tuple[FixedDelayAecCaptureChunk, ...]


class SPI_ECHO_SERVICER:
    CMD_SET = DeviceCntrlCMD(37, 10, 128)
    CMD_GET = DeviceCntrlCMD(37, 11 | CntrlProto.CMD_READ_BIT, 128)


@dataclass
class DeviceCntrlStatusRegister:
    device_status: int
    gpio_port_a: int
    gpio_port_b: int

    @classmethod
    def from_bytes(cls, data: bytes) -> Self:
        return cls(*map(int, data[:3]))


class XMOSDeviceCntrl:
    def __init__(self, cfg: DeviceCntrlConfig | None = None) -> None:
        self.cfg = cfg or DeviceCntrlConfig()
        self.spi_bus = self.cfg.bus
        self.spi_dev = self.cfg.dev
        self.max_speed_hz = self.cfg.max_speed_hz
        self.mode = self.cfg.mode
        self.bits_per_word = self.cfg.bits_per_word
        self.status_reg_len = self.cfg.status_reg_len
        self.protocol_version = self.cfg.protocol_version

        self._spi = None
        self.dc_status_register_ = bytearray(self.status_reg_len)
        self._may_have_stale_payload = False
        self._lock_fd: int | None = None
        self._lock_path = os.getenv("SAT1_XMOS_SPI_LOCK", "/tmp/sat1_xmos_spi.lock")
        self._lock_timeout_s = float(os.getenv("SAT1_XMOS_SPI_LOCK_TIMEOUT_S", "2.0"))
        self._transfer_count = 0

    @staticmethod
    def _fmt_bytes(data: Sequence[int], limit: int = 12) -> str:
        shown = list(data[:limit])
        suffix = "" if len(data) <= limit else " ..."
        return " ".join(f"{b:02x}" for b in shown) + suffix

    def open(self) -> None:
        if self._spi is not None:
            return
        if spidev is None:  # pragma: no cover
            raise RuntimeError("spidev not available")
        self._acquire_lock()
        spi = spidev.SpiDev()
        spi.open(self.spi_bus, self.spi_dev)  # e.g., /dev/spidev0.0
        spi.max_speed_hz = self.max_speed_hz
        spi.mode = self.mode
        spi.bits_per_word = self.bits_per_word
        self._spi = spi
        log.debug(
            "SPI opened bus=%d dev=%d speed=%dHz mode=%d",
            self.spi_bus,
            self.spi_dev,
            self.max_speed_hz,
            self.mode,
        )

    def close(self) -> None:
        if self._spi is not None:
            try:
                self._spi.close()
            except Exception:
                pass
            self._spi = None
        self._release_lock()

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()

    def _acquire_lock(self) -> None:
        if self._lock_fd is not None:
            return
        lock_fd = os.open(self._lock_path, os.O_CREAT | os.O_RDWR, 0o644)
        deadline = time.monotonic() + max(0.0, self._lock_timeout_s)
        while True:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._lock_fd = lock_fd
                return
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(lock_fd)
                    raise RuntimeError(f"SPI lock busy (path={self._lock_path})")
                sleep(0.05)

    def _release_lock(self) -> None:
        if self._lock_fd is None:
            return
        try:
            fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            os.close(self._lock_fd)
        except Exception:
            pass
        self._lock_fd = None

    def dump_config(self) -> dict:
        """Return a small config/status dict (for printing/logging)."""
        return {
            "spi": f"/dev/spidev{self.spi_bus}.{self.spi_dev}",
            "speed_hz": self.max_speed_hz,
            "mode": self.mode,
            "bits": self.bits_per_word,
            "reg_len": self.status_reg_len,
            "protocol_version": f"0x{self.protocol_version:02x}",
        }

    def send_cmd(
        self, cmd: DeviceCntrlCMD, payload: bytes | bytearray | None = None
    ) -> tuple[bool, bytes | None]:
        return self.transfer(cmd.resource_id, cmd.command_id, payload, cmd.payload_len)

    @staticmethod
    def _validate_channel_index(channel_index: int) -> int:
        if not 0 <= channel_index <= 7:
            raise ValueError("channel index must be in range 0..7")
        return channel_index

    @staticmethod
    def _validate_upsample_channel_index(channel_index: int) -> int:
        if channel_index == AUDIO_PIPELINE_CONTROL.MIC_OUTPUT_VIRTUAL_SYNC_CHANNEL:
            return channel_index
        return XMOSDeviceCntrl._validate_channel_index(channel_index)

    @staticmethod
    def _validate_channel_map(
        name: str, values: Sequence[int], expected_len: int
    ) -> tuple[int, ...]:
        if len(values) != expected_len:
            raise ValueError(f"{name} must contain {expected_len} values")
        return tuple(XMOSDeviceCntrl._validate_channel_index(value) for value in values)

    @staticmethod
    def _validate_upsample_channel_map(
        name: str, values: Sequence[int], expected_len: int
    ) -> tuple[int, ...]:
        if len(values) != expected_len:
            raise ValueError(f"{name} must contain {expected_len} values")
        return tuple(
            XMOSDeviceCntrl._validate_upsample_channel_index(value) for value in values
        )

    @staticmethod
    def _validate_bool_u8(name: str, value: bool | int) -> int:
        if isinstance(value, bool):
            return int(value)
        if value in (0, 1):
            return int(value)
        raise ValueError(f"{name} must be 0/1 or bool")

    @staticmethod
    def decode_mic_output_settings(data: bytes) -> MicOutputSettings:
        if len(data) != 10:
            raise ValueError(
                f"expected 10 bytes for mic output settings, got {len(data)}"
            )
        unpacked = struct.unpack("<10B", data)
        return MicOutputSettings(
            pack_extra_upsample_channels=unpacked[0],
            i2s_channel_map=(unpacked[1], unpacked[2]),
            upsample_channel_map=(
                unpacked[3],
                unpacked[4],
                unpacked[5],
                unpacked[6],
                unpacked[7],
                unpacked[8],
            ),
            overwrite_ref_with_ic_ns_output=unpacked[9],
        )

    @staticmethod
    def decode_speaker_settings(data: bytes) -> SpeakerSettings:
        if len(data) != 2:
            raise ValueError(f"expected 2 bytes for speaker settings, got {len(data)}")
        eq_enabled, eq_profile_id = struct.unpack("<2B", data)
        return SpeakerSettings(eq_enabled=eq_enabled, eq_profile_id=eq_profile_id)

    @staticmethod
    def decode_mic_input_settings(data: bytes) -> MicInputSettings:
        if len(data) != 16:
            raise ValueError(
                f"expected 16 bytes for mic input settings, got {len(data)}"
            )
        unpacked = struct.unpack("<2i2B6B", data)
        mic_gain, ref_gain, ref_mode, mic_mode, r0, r1, m0, m1, m2, m3 = unpacked
        return MicInputSettings(
            mic_gain=mic_gain,
            ref_gain=ref_gain,
            ref_source_mode=ref_mode,
            mic_source_mode=mic_mode,
            ref_input_channel_map=(r0, r1),
            mic_input_channel_map=(m0, m1, m2, m3),
        )

    @staticmethod
    def decode_doa_reading(data: bytes) -> DoaReading:
        if len(data) != 8:
            raise ValueError(f"expected 8 bytes for DoA reading, got {len(data)}")
        doa_mrad, seq, valid, _reserved = struct.unpack("<iHBB", data)
        return DoaReading(doa_mrad=doa_mrad, seq=seq, valid=valid)

    @staticmethod
    def decode_mic_input_debug_stats(data: bytes) -> MicInputDebugStats:
        if len(data) != 20:
            raise ValueError(
                f"expected 20 bytes for mic input debug stats, got {len(data)}"
            )
        frame_counter, m0, m1, m2, m3 = struct.unpack("<IIIII", data)
        return MicInputDebugStats(
            frame_counter=frame_counter,
            mic_mean_abs=(m0, m1, m2, m3),
        )

    @staticmethod
    def decode_mic_input_packaged_snapshot(data: bytes) -> MicInputPackagedSnapshot:
        if len(data) != 184:
            raise ValueError(
                f"expected 184 bytes for mic input packaged snapshot, got {len(data)}"
            )
        magic, guard_a, guard_b, frame_counter = struct.unpack_from("<4I", data, 0)
        mic_map = struct.unpack_from("<4B", data, 16)
        sample_count = struct.unpack_from("<I", data, 20)[0]
        lanes = struct.unpack_from("<24i", data, 24)
        mapped = struct.unpack_from("<16i", data, 120)

        packaged_lane_samples = tuple(
            tuple(lanes[i * 4 : (i + 1) * 4]) for i in range(6)
        )
        mapped_mic_samples = tuple(tuple(mapped[i * 4 : (i + 1) * 4]) for i in range(4))

        return MicInputPackagedSnapshot(
            magic=magic,
            guard_a=guard_a,
            guard_b=guard_b,
            frame_counter=frame_counter,
            mic_input_channel_map=tuple(mic_map),
            sample_count=sample_count,
            packaged_lane_samples=packaged_lane_samples,
            mapped_mic_samples=mapped_mic_samples,
        )

    @staticmethod
    def decode_spk_input_packaged_snapshot(data: bytes) -> SpkInputPackagedSnapshot:
        if len(data) != 116:
            raise ValueError(
                f"expected 116 bytes for speaker input packaged snapshot, got {len(data)}"
            )
        magic, guard_a, guard_b, frame_counter, sample_count = struct.unpack_from(
            "<5I", data, 0
        )
        lanes = struct.unpack_from("<24i", data, 20)
        packaged_lane_samples = tuple(
            tuple(lanes[i * 4 : (i + 1) * 4]) for i in range(6)
        )
        return SpkInputPackagedSnapshot(
            magic=magic,
            guard_a=guard_a,
            guard_b=guard_b,
            frame_counter=frame_counter,
            sample_count=sample_count,
            packaged_lane_samples=packaged_lane_samples,
        )

    @staticmethod
    def decode_mic_output_packaged_snapshot(data: bytes) -> MicOutputPackagedSnapshot:
        if len(data) != 128:
            raise ValueError(
                f"expected 128 bytes for mic output packaged snapshot, got {len(data)}"
            )
        magic, guard_a, guard_b, frame_counter = struct.unpack_from("<4I", data, 0)
        pack_extra = data[16]
        i2s_channel_map = struct.unpack_from("<2B", data, 17)
        upsample_channel_map = struct.unpack_from("<6B", data, 19)
        sample_count = struct.unpack_from("<I", data, 28)[0]
        lanes = struct.unpack_from("<24i", data, 32)
        packaged_lane_samples = tuple(
            tuple(lanes[i * 4 : (i + 1) * 4]) for i in range(6)
        )
        return MicOutputPackagedSnapshot(
            magic=magic,
            guard_a=guard_a,
            guard_b=guard_b,
            frame_counter=frame_counter,
            pack_extra_upsample_channels=pack_extra,
            i2s_channel_map=tuple(i2s_channel_map),
            upsample_channel_map=tuple(upsample_channel_map),
            sample_count=sample_count,
            packaged_lane_samples=packaged_lane_samples,
        )

    @staticmethod
    def decode_audio_pipeline_debug_counters(
        data: bytes,
    ) -> AudioPipelineDebugCounters:
        if len(data) != 44:
            raise ValueError(
                f"expected 44 bytes for audio pipeline debug counters, got {len(data)}"
            )
        return AudioPipelineDebugCounters(*struct.unpack("<11I", data))

    @staticmethod
    def decode_fixed_delay_stage_snapshot(data: bytes) -> FixedDelayStageSnapshot:
        if len(data) != 196:
            raise ValueError(
                f"expected 196 bytes for fixed-delay stage snapshot, got {len(data)}"
            )
        header = struct.unpack_from("<8I", data, 0)
        mic = struct.unpack_from("<8i", data, 32)
        ref = struct.unpack_from("<8i", data, 64)
        aec = struct.unpack_from("<8i", data, 96)
        ic = struct.unpack_from("<4i", data, 128)
        ns = struct.unpack_from("<4i", data, 144)
        agc = struct.unpack_from("<4i", data, 160)
        tail = struct.unpack_from("<5i", data, 176)
        return FixedDelayStageSnapshot(
            magic=header[0],
            aec_frame_counter=header[1],
            ic_frame_counter=header[2],
            ns_frame_counter=header[3],
            agc_frame_counter=header[4],
            sample_count=header[5],
            aec_x_energy_recalc_bin=header[6],
            reserved=header[7],
            mic_input=(tuple(mic[:4]), tuple(mic[4:8])),
            ref_input=(tuple(ref[:4]), tuple(ref[4:8])),
            aec_output=(tuple(aec[:4]), tuple(aec[4:8])),
            ic_output=tuple(ic),
            ns_output=tuple(ns),
            agc_output=tuple(agc),
            vnr_pred_flag=tail[0],
            aec_ref_power_mant=tail[1],
            aec_ref_power_exp=tail[2],
            aec_corr_factor_mant=tail[3],
            aec_corr_factor_exp=tail[4],
        )

    @staticmethod
    def decode_fixed_delay_aec_capture_status(
        data: bytes,
    ) -> FixedDelayAecCaptureStatus:
        if len(data) != AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_STATUS_LEN:
            raise ValueError(
                f"expected 24 bytes for fixed-delay AEC capture status, got {len(data)}"
            )
        unpacked = struct.unpack_from("<4I3H2B", data, 0)
        return FixedDelayAecCaptureStatus(*unpacked)

    @staticmethod
    def decode_fixed_delay_aec_capture_chunk(
        data: bytes,
    ) -> FixedDelayAecCaptureChunk:
        if len(data) != AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_CHUNK_LEN:
            raise ValueError(
                "expected "
                f"{AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_CHUNK_LEN} "
                f"bytes for fixed-delay AEC capture chunk, got {len(data)}"
            )
        magic, capture_id, chunk_index, chunk_count, valid_bytes, _reserved = struct.unpack_from(
            "<IIHHBB", data, 0
        )
        chunk_data = bytes(
            data[
                14 : 14
                + AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_CHUNK_DATA_BYTES
            ]
        )
        return FixedDelayAecCaptureChunk(
            magic=magic,
            capture_id=capture_id,
            chunk_index=chunk_index,
            chunk_count=chunk_count,
            valid_bytes=valid_bytes,
            data=chunk_data,
        )

    @staticmethod
    def decode_fixed_delay_aec_capture_probe(
        data: bytes,
    ) -> FixedDelayAecCaptureProbe:
        if len(data) != AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_PROBE_LEN:
            raise ValueError(
                "expected "
                f"{AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_PROBE_LEN} "
                f"bytes for fixed-delay AEC capture probe, got {len(data)}"
            )
        (
            magic,
            marker,
            base_frame_counter,
            total_bytes,
            selected_chunk,
            chunk_count,
            frames_captured,
            prefix_sample_count,
            prefix_frame_index,
            prefix_sample_index,
        ) = struct.unpack_from("<IIIIHHHHHH", data, 0)
        offset = struct.calcsize("<IIIIHHHHHH")
        sample_count = AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_PREFIX_SAMPLES
        mic_values = struct.unpack_from(f"<{2 * sample_count}i", data, offset)
        offset += 2 * sample_count * 4
        ref_values = struct.unpack_from(f"<{2 * sample_count}i", data, offset)
        return FixedDelayAecCaptureProbe(
            magic=magic,
            marker=marker,
            base_frame_counter=base_frame_counter,
            total_bytes=total_bytes,
            selected_chunk=selected_chunk,
            chunk_count=chunk_count,
            frames_captured=frames_captured,
            prefix_sample_count=prefix_sample_count,
            prefix_frame_index=prefix_frame_index,
            prefix_sample_index=prefix_sample_index,
            mic_input=(
                tuple(int(v) for v in mic_values[:sample_count]),
                tuple(int(v) for v in mic_values[sample_count:]),
            ),
            ref_input=(
                tuple(int(v) for v in ref_values[:sample_count]),
                tuple(int(v) for v in ref_values[sample_count:]),
            ),
        )

    @staticmethod
    def _validate_mode(name: str, value: int, allowed: set[int]) -> int:
        if value not in allowed:
            choices = ", ".join(str(v) for v in sorted(allowed))
            raise ValueError(f"{name} must be one of {{{choices}}}")
        return int(value)

    @staticmethod
    def encode_mic_output_partial(
        *,
        pack_extra_upsample_channels: bool | int | None = None,
        i2s_channel_map: Sequence[int] | None = None,
        upsample_channel_map: Sequence[int] | None = None,
        overwrite_ref_with_ic_ns_output: bool | int | None = None,
    ) -> bytes:
        field_mask = 0
        pack_enable = 0
        i2s_map = [0, 0]
        packed_map = [0] * AUDIO_PIPELINE_CONTROL.MIC_OUTPUT_PACKED_CHANNEL_COUNT
        overwrite_ref = 0

        if pack_extra_upsample_channels is not None:
            field_mask |= AUDIO_PIPELINE_CONTROL.MIC_OUTPUT_FIELD_PACK_ENABLE
            pack_enable = XMOSDeviceCntrl._validate_bool_u8(
                "pack_extra_upsample_channels", pack_extra_upsample_channels
            )

        if i2s_channel_map is not None:
            field_mask |= AUDIO_PIPELINE_CONTROL.MIC_OUTPUT_FIELD_I2S_CHANNEL_MAP
            validated = XMOSDeviceCntrl._validate_channel_map(
                "i2s_channel_map",
                i2s_channel_map,
                AUDIO_PIPELINE_CONTROL.MIC_OUTPUT_I2S_CHANNEL_COUNT,
            )
            i2s_map[:] = validated

        if upsample_channel_map is not None:
            field_mask |= AUDIO_PIPELINE_CONTROL.MIC_OUTPUT_FIELD_PACKED_CHANNEL_MAP
            validated = XMOSDeviceCntrl._validate_upsample_channel_map(
                "upsample_channel_map",
                upsample_channel_map,
                AUDIO_PIPELINE_CONTROL.MIC_OUTPUT_PACKED_CHANNEL_COUNT,
            )
            packed_map[:] = validated

        if overwrite_ref_with_ic_ns_output is not None:
            field_mask |= (
                AUDIO_PIPELINE_CONTROL.MIC_OUTPUT_FIELD_OVERWRITE_REF_WITH_IC_NS_OUTPUT
            )
            overwrite_ref = XMOSDeviceCntrl._validate_bool_u8(
                "overwrite_ref_with_ic_ns_output", overwrite_ref_with_ic_ns_output
            )

        if field_mask == 0:
            raise ValueError("at least one mic output setting must be provided")

        return struct.pack(
            "<I10B2x",
            field_mask,
            pack_enable,
            i2s_map[0],
            i2s_map[1],
            packed_map[0],
            packed_map[1],
            packed_map[2],
            packed_map[3],
            packed_map[4],
            packed_map[5],
            overwrite_ref,
        )

    @staticmethod
    def encode_speaker_settings_partial(
        *,
        eq_enabled: bool | int | None = None,
        eq_profile_id: int | None = None,
    ) -> bytes:
        field_mask = 0
        enabled_value = 0
        profile_value = 0

        if eq_enabled is not None:
            field_mask |= AUDIO_PIPELINE_CONTROL.SPEAKER_FIELD_EQ_ENABLED
            enabled_value = XMOSDeviceCntrl._validate_bool_u8("eq_enabled", eq_enabled)

        if eq_profile_id is not None:
            if not 0 <= eq_profile_id <= 0xFF:
                raise ValueError("eq_profile_id must fit into one byte")
            field_mask |= AUDIO_PIPELINE_CONTROL.SPEAKER_FIELD_EQ_PROFILE_ID
            profile_value = eq_profile_id

        if field_mask == 0:
            raise ValueError("at least one speaker setting must be provided")

        return struct.pack("<I2B2x", field_mask, enabled_value, profile_value)

    @staticmethod
    def encode_mic_input_settings_partial(
        *,
        mic_gain: int | None = None,
        ref_gain: int | None = None,
        ref_source_mode: int | None = None,
        mic_source_mode: int | None = None,
        ref_input_channel_map: Sequence[int] | None = None,
        mic_input_channel_map: Sequence[int] | None = None,
    ) -> bytes:
        field_mask = 0
        mic_gain_value = 0
        ref_gain_value = 0
        ref_source_mode_value = 0
        mic_source_mode_value = 0
        ref_map = [0, 0]
        mic_map = [0, 0, 0, 0]

        if mic_gain is not None:
            field_mask |= AUDIO_PIPELINE_CONTROL.MIC_INPUT_FIELD_MIC_GAIN
            mic_gain_value = int(mic_gain)

        if ref_gain is not None:
            field_mask |= AUDIO_PIPELINE_CONTROL.MIC_INPUT_FIELD_REF_GAIN
            ref_gain_value = int(ref_gain)

        if ref_source_mode is not None:
            field_mask |= AUDIO_PIPELINE_CONTROL.MIC_INPUT_FIELD_REF_SOURCE_MODE
            ref_source_mode_value = XMOSDeviceCntrl._validate_mode(
                "ref_source_mode",
                int(ref_source_mode),
                {
                    AUDIO_PIPELINE_CONTROL.REF_SOURCE_LEGACY_DOWNSAMPLED,
                    AUDIO_PIPELINE_CONTROL.REF_SOURCE_PACKAGED_INPUT,
                },
            )

        if mic_source_mode is not None:
            field_mask |= AUDIO_PIPELINE_CONTROL.MIC_INPUT_FIELD_MIC_SOURCE_MODE
            mic_source_mode_value = XMOSDeviceCntrl._validate_mode(
                "mic_source_mode",
                int(mic_source_mode),
                {
                    AUDIO_PIPELINE_CONTROL.MIC_SOURCE_PDM,
                    AUDIO_PIPELINE_CONTROL.MIC_SOURCE_PACKAGED_INPUT,
                },
            )

        if ref_input_channel_map is not None:
            field_mask |= AUDIO_PIPELINE_CONTROL.MIC_INPUT_FIELD_REF_INPUT_CHANNEL_MAP
            validated = XMOSDeviceCntrl._validate_channel_map(
                "ref_input_channel_map", ref_input_channel_map, 2
            )
            ref_map[:] = validated

        if mic_input_channel_map is not None:
            field_mask |= AUDIO_PIPELINE_CONTROL.MIC_INPUT_FIELD_MIC_INPUT_CHANNEL_MAP
            validated = XMOSDeviceCntrl._validate_channel_map(
                "mic_input_channel_map", mic_input_channel_map, 4
            )
            mic_map[:] = validated

        if field_mask == 0:
            raise ValueError("at least one mic input setting must be provided")

        return struct.pack(
            "<I2i2B6B",
            field_mask,
            mic_gain_value,
            ref_gain_value,
            ref_source_mode_value,
            mic_source_mode_value,
            ref_map[0],
            ref_map[1],
            mic_map[0],
            mic_map[1],
            mic_map[2],
            mic_map[3],
        )

    def get_mic_output_settings(self) -> MicOutputSettings:
        ok, data = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_OUTPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_GET_SETTINGS,
            None,
            10,
        )
        if not ok or data is None:
            raise RuntimeError("Failed to read mic output settings")
        return self.decode_mic_output_settings(data)

    def set_mic_output_settings_partial(
        self,
        *,
        pack_extra_upsample_channels: bool | int | None = None,
        i2s_channel_map: Sequence[int] | None = None,
        upsample_channel_map: Sequence[int] | None = None,
        overwrite_ref_with_ic_ns_output: bool | int | None = None,
    ) -> bool:
        payload = self.encode_mic_output_partial(
            pack_extra_upsample_channels=pack_extra_upsample_channels,
            i2s_channel_map=i2s_channel_map,
            upsample_channel_map=upsample_channel_map,
            overwrite_ref_with_ic_ns_output=overwrite_ref_with_ic_ns_output,
        )
        ok, _ = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_OUTPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_SET_SETTINGS_PARTIAL,
            payload,
            0,
        )
        return ok

    def get_speaker_settings(self) -> SpeakerSettings:
        ok, data = self.transfer(
            AUDIO_PIPELINE_CONTROL.SPEAKER_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_GET_SETTINGS,
            None,
            2,
        )
        if not ok or data is None:
            raise RuntimeError("Failed to read speaker settings")
        return self.decode_speaker_settings(data)

    def set_speaker_settings_partial(
        self,
        *,
        eq_enabled: bool | int | None = None,
        eq_profile_id: int | None = None,
    ) -> bool:
        payload = self.encode_speaker_settings_partial(
            eq_enabled=eq_enabled,
            eq_profile_id=eq_profile_id,
        )
        ok, _ = self.transfer(
            AUDIO_PIPELINE_CONTROL.SPEAKER_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_SET_SETTINGS_PARTIAL,
            payload,
            0,
        )
        return ok

    def get_mic_input_settings(self) -> MicInputSettings:
        ok, data = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_INPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_GET_SETTINGS,
            None,
            16,
        )
        if not ok or data is None:
            raise RuntimeError("Failed to read mic input settings")
        return self.decode_mic_input_settings(data)

    def get_available_mic_count(self) -> int:
        ok, data = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_INPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_GET_AVAILABLE_MIC_COUNT,
            None,
            1,
        )
        if not ok or data is None or len(data) != 1:
            raise RuntimeError("Failed to read available mic count")
        return data[0]

    def get_doa_raw(self) -> DoaReading:
        ok, data = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_INPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_GET_DOA_RAW,
            None,
            8,
        )
        if not ok or data is None:
            raise RuntimeError("Failed to read raw DoA")
        return self.decode_doa_reading(data)

    def get_doa_smooth(self) -> DoaReading:
        ok, data = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_INPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_GET_DOA_SMOOTH,
            None,
            8,
        )
        if not ok or data is None:
            raise RuntimeError("Failed to read smooth DoA")
        return self.decode_doa_reading(data)

    def get_mic_input_debug_stats(self) -> MicInputDebugStats:
        ok, data = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_INPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_GET_MIC_INPUT_DEBUG_STATS,
            None,
            20,
        )
        if not ok or data is None:
            raise RuntimeError("Failed to read mic input debug stats")
        return self.decode_mic_input_debug_stats(data)

    def get_mic_input_packaged_snapshot(self) -> MicInputPackagedSnapshot:
        ok, data = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_INPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_GET_MIC_INPUT_PACKAGED_SNAPSHOT,
            None,
            184,
        )
        if not ok or data is None:
            raise RuntimeError("Failed to read mic input packaged snapshot")
        return self.decode_mic_input_packaged_snapshot(data)

    def get_spk_input_packaged_snapshot(self) -> SpkInputPackagedSnapshot:
        ok, data = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_INPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_GET_SPK_INPUT_PACKAGED_SNAPSHOT,
            None,
            116,
        )
        if not ok or data is None:
            raise RuntimeError("Failed to read speaker input packaged snapshot")
        return self.decode_spk_input_packaged_snapshot(data)

    def get_mic_output_packaged_snapshot(self) -> MicOutputPackagedSnapshot:
        ok, data = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_OUTPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_GET_MIC_OUTPUT_PACKAGED_SNAPSHOT,
            None,
            128,
        )
        if not ok or data is None:
            raise RuntimeError("Failed to read mic output packaged snapshot")
        return self.decode_mic_output_packaged_snapshot(data)

    def get_mic_input_pipeline_debug_counters(self) -> AudioPipelineDebugCounters:
        ok, data = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_INPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_GET_PIPELINE_DEBUG_COUNTERS,
            None,
            44,
        )
        if not ok or data is None:
            raise RuntimeError("Failed to read mic input pipeline debug counters")
        return self.decode_audio_pipeline_debug_counters(data)

    def get_mic_output_pipeline_debug_counters(self) -> AudioPipelineDebugCounters:
        ok, data = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_OUTPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_GET_PIPELINE_DEBUG_COUNTERS,
            None,
            44,
        )
        if not ok or data is None:
            raise RuntimeError("Failed to read mic output pipeline debug counters")
        return self.decode_audio_pipeline_debug_counters(data)

    def get_fixed_delay_stage_snapshot(self) -> FixedDelayStageSnapshot:
        ok, data = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_OUTPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_GET_FIXED_DELAY_STAGE_SNAPSHOT,
            None,
            196,
        )
        if not ok or data is None:
            raise RuntimeError("Failed to read fixed-delay stage snapshot")
        return self.decode_fixed_delay_stage_snapshot(data)

    def arm_fixed_delay_aec_capture(self, request_id: int) -> bool:
        payload = struct.pack(
            "<II",
            AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_MAGIC,
            int(request_id) & 0xFFFFFFFF,
        )
        ok, _ = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_INPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_ARM_FIXED_DELAY_AEC_CAPTURE,
            payload,
            0,
        )
        return ok

    def get_fixed_delay_aec_capture_status(self) -> FixedDelayAecCaptureStatus:
        ok, data = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_INPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_GET_FIXED_DELAY_AEC_CAPTURE_STATUS,
            None,
            AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_STATUS_LEN,
        )
        if not ok or data is None:
            raise RuntimeError("Failed to read fixed-delay AEC capture status")
        status = self.decode_fixed_delay_aec_capture_status(data)
        if status.magic != AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_MAGIC:
            raise RuntimeError(
                f"Fixed-delay AEC capture status magic mismatch: 0x{status.magic:08x}"
            )
        return status

    def select_fixed_delay_aec_capture_chunk(self, chunk_index: int) -> bool:
        if not 0 <= chunk_index <= 0xFFFF:
            raise ValueError("chunk_index must fit into uint16")
        payload = struct.pack("<HH", int(chunk_index), 0)
        ok, _ = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_INPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_SELECT_FIXED_DELAY_AEC_CAPTURE_CHUNK,
            payload,
            0,
        )
        return ok

    def get_fixed_delay_aec_capture_chunk(self) -> FixedDelayAecCaptureChunk:
        ok, data = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_INPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_GET_FIXED_DELAY_AEC_CAPTURE_CHUNK,
            None,
            AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_CHUNK_LEN,
        )
        if not ok or data is None:
            raise RuntimeError("Failed to read fixed-delay AEC capture chunk")
        chunk = self.decode_fixed_delay_aec_capture_chunk(data)
        if chunk.magic != AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_MAGIC:
            raise RuntimeError(
                f"Fixed-delay AEC capture chunk magic mismatch: 0x{chunk.magic:08x}"
            )
        if (
            chunk.valid_bytes
            > AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_CHUNK_DATA_BYTES
        ):
            raise RuntimeError(
                "Fixed-delay AEC capture chunk valid_bytes exceeds payload size: "
                f"{chunk.valid_bytes}"
            )
        return chunk

    def get_fixed_delay_aec_capture_probe(self) -> FixedDelayAecCaptureProbe:
        ok, data = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_INPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_GET_FIXED_DELAY_AEC_CAPTURE_PROBE,
            None,
            AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_PROBE_LEN,
        )
        if not ok or data is None:
            raise RuntimeError("Failed to read fixed-delay AEC capture probe")
        probe = self.decode_fixed_delay_aec_capture_probe(data)
        if probe.magic != AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_MAGIC:
            raise RuntimeError(
                f"Fixed-delay AEC capture probe magic mismatch: 0x{probe.magic:08x}"
            )
        return probe

    def read_fixed_delay_aec_capture(self) -> FixedDelayAecCapture:
        deadline = time.monotonic() + 2.0
        while True:
            status = self.get_fixed_delay_aec_capture_status()
            if (
                status.state == AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_STATE_DONE
                and status.frames_captured
                >= AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_FRAMES
            ):
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "Fixed-delay AEC capture did not complete before read: "
                    f"state={status.state} frames_captured={status.frames_captured}"
                )
            sleep(0.01)
        chunk_count = int(status.chunk_count)
        if chunk_count > AUDIO_PIPELINE_CONTROL.FIXED_DELAY_AEC_CAPTURE_CHUNKS:
            raise RuntimeError(
                "Fixed-delay AEC capture chunk_count exceeds expected maximum: "
                f"{chunk_count}"
            )
        chunks: list[FixedDelayAecCaptureChunk] = []
        data_parts: list[bytes] = []
        for chunk_index in range(chunk_count):
            if not self.select_fixed_delay_aec_capture_chunk(chunk_index):
                raise RuntimeError(
                    f"Failed to select fixed-delay AEC chunk {chunk_index}"
                )
            chunk = self.get_fixed_delay_aec_capture_chunk()
            if chunk.chunk_index != chunk_index:
                raise RuntimeError(
                    "Fixed-delay AEC capture chunk index mismatch: "
                    f"expected {chunk_index}, got {chunk.chunk_index}"
                )
            chunks.append(chunk)
            data_parts.append(bytes(chunk.data[: chunk.valid_bytes]))
        return FixedDelayAecCapture(
            status=status,
            data=b"".join(data_parts),
            chunks=tuple(chunks),
        )

    def set_mic_input_settings_partial(
        self,
        *,
        mic_gain: int | None = None,
        ref_gain: int | None = None,
        ref_source_mode: int | None = None,
        mic_source_mode: int | None = None,
        ref_input_channel_map: Sequence[int] | None = None,
        mic_input_channel_map: Sequence[int] | None = None,
    ) -> bool:
        payload = self.encode_mic_input_settings_partial(
            mic_gain=mic_gain,
            ref_gain=ref_gain,
            ref_source_mode=ref_source_mode,
            mic_source_mode=mic_source_mode,
            ref_input_channel_map=ref_input_channel_map,
            mic_input_channel_map=mic_input_channel_map,
        )
        ok, _ = self.transfer(
            AUDIO_PIPELINE_CONTROL.MIC_INPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.CMD_SET_SETTINGS_PARTIAL,
            payload,
            0,
        )
        return ok

    def _drain_pending_read_payloads(self, read_payload_len: int) -> None:
        """
        Drain stale payload-available frames before issuing a fresh read command.

        If a previous read transaction was interrupted, the next read can otherwise
        consume an old payload frame and decode garbage.
        """
        drain_len = max(3, self._read_response_len(read_payload_len))
        for _ in range(3):
            rx = self._xfer([0x00] * drain_len)
            if not rx or rx[0] != CntrlProto.RET_PAYLOAD_AVAILABLE:
                break

    def _read_request_payload_len(self, read_payload_len: int) -> int:
        # Existing 0x10 servicers and 0x11 servicers both reserve one byte for
        # command status in the requested read payload. The transport framing is
        # where the protocols differ.
        return read_payload_len + 1

    def _read_response_len(self, read_payload_len: int) -> int:
        return 1 + self._read_request_payload_len(read_payload_len)

    def _decode_read_response(
        self,
        resource_id: int,
        command: int,
        rx2: Sequence[int],
        read_payload_len: int,
    ) -> tuple[bool, bytes | None] | None:
        legacy_dfu_payload = (
            resource_id == DFU_SERVICER.CMD_GET_VERSION.resource_id
            and command == DFU_SERVICER.CMD_GET_VERSION.command_id
            and rx2[0] == 0x00
        )
        legacy_audio_payload = rx2[0] == 0x00 and resource_id in {
            AUDIO_PIPELINE_CONTROL.MIC_OUTPUT_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.SPEAKER_SETTINGS_RES_ID,
            AUDIO_PIPELINE_CONTROL.MIC_INPUT_SETTINGS_RES_ID,
        }
        if legacy_dfu_payload or legacy_audio_payload:
            if len(rx2) < (1 + read_payload_len):
                return None
            data = bytes(rx2[1 : 1 + read_payload_len]) if read_payload_len > 0 else b""
            return (True, data)

        if rx2[0] != CntrlProto.RET_PAYLOAD_AVAILABLE:
            return None

        if self.protocol_version == CONTROL_VERSION_0_11:
            if len(rx2) < (2 + read_payload_len):
                return None
            command_status = rx2[1]
            if command_status != CONTROL_SUCCESS:
                log.debug("read command failed with status 0x%02x", command_status)
                return (False, None)
            data_start = 2
        else:
            if len(rx2) < (1 + read_payload_len):
                return None
            data_start = 1

        data = (
            bytes(rx2[data_start : data_start + read_payload_len])
            if read_payload_len > 0
            else b""
        )
        return (True, data)

    def transfer(
        self,
        resource_id: int,
        command: int,
        payload: bytes | bytearray | None,
        read_payload_len: int,
    ) -> tuple[bool, bytes | None]:
        """
        Perform a command transaction.
        SPI operates in duplex mode for each byte sent, one is received.

        Wire format (phase 1):
            [resource_id, command, plen_with_readflag, <payload bytes>, <dummy for status…>]
        If READ bit is set, a second short read is performed:
            [0, 0, 0, …] (length = read_len + 3) and payload is returned from index 1..N.

        Returns: (success, response_bytes | None)
        Side effect: updates self.dc_status_register if a status report is observed.
        """
        write_payload = bytes(payload) if payload else b""
        write_payload_len = len(write_payload)
        if command & CntrlProto.CMD_READ_BIT:
            req_payload_len = self._read_request_payload_len(read_payload_len)
            if self._may_have_stale_payload:
                self._drain_pending_read_payloads(read_payload_len)
                self._may_have_stale_payload = False
        else:
            req_payload_len = write_payload_len

        # If necessary, we append "dummy" bytes to always allow the device to push the full status register
        status_dummies = max(0, self.status_reg_len - req_payload_len - 1)
        tx = bytearray(3 + req_payload_len + status_dummies)
        tx[0] = resource_id & 0xFF
        tx[1] = command & 0xFF
        tx[2] = req_payload_len & 0xFF
        if write_payload:
            tx[3 : 3 + write_payload_len] = write_payload

        self._transfer_count += 1
        if self._transfer_count == 1:
            log.info(
                "SPI transfer #1 tx_len=%d header=%02x %02x %02x tx=%s",
                len(tx),
                tx[0],
                tx[1],
                tx[2],
                self._fmt_bytes(tx),
            )

        # Retry up to 3 times if device is busy
        for _ in range(5):
            rx = self._xfer(tx)
            if len(rx) < 3:
                log.debug("transfer: short header frame len=%d", len(rx))
                return (False, None)
            # Not responding at all?
            if (rx[0] + rx[1] + rx[2]) == 0:
                log.warning(
                    "transfer: no response (sum header == 0) tx=%s rx=%s",
                    self._fmt_bytes(tx),
                    self._fmt_bytes(rx),
                )
                return (False, None)

            # Transmission got accepted
            if rx[0] != CntrlProto.RET_IGNORED_IN_DEVICE:
                break

            sleep(0.1)
        else:
            # All sending attempts got ignored by the device, give up
            return (False, None)

        # Status register report?
        if rx[0] == CntrlProto.CNTRL_RES_ID and (
            rx[1] != CntrlProto.RET_PAYLOAD_AVAILABLE
        ):
            # [{CNTRL_RES_ID}, {last_cmd_status}] + {status_register}
            n = min(self.status_reg_len, len(rx) - 2)
            if n > 0:
                self.dc_status_register_[:n] = bytes(rx[2 : 2 + n])

        if command & CntrlProto.CMD_READ_BIT:
            # If READ command, do second phase to fetch the payload
            for _ in range(10):
                # send no-op command (0,0,0) for receiving the pending payload
                write_read_len = max(3, self._read_response_len(read_payload_len))
                rx2 = self._xfer([0x00] * (write_read_len))
                # same ignored retry pattern?
                if rx2[0] == CntrlProto.RET_IGNORED_IN_DEVICE:
                    sleep(0.1)
                    continue

                decoded = self._decode_read_response(
                    resource_id, command, rx2, read_payload_len
                )
                if decoded is None:
                    sleep(0.05)
                    continue

                self._may_have_stale_payload = False
                return decoded

            self._may_have_stale_payload = True
            return (False, None)

        # WRITE completed
        return (True, None)

    def _xfer(self, tx: Sequence[int]) -> list[int]:
        if self._spi is None:
            raise RuntimeError("SPI not open")
        # xfer2 keeps CS asserted across the list; full duplex
        return self._spi.xfer2(list(tx))
