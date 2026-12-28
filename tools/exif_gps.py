#!/usr/bin/env python3
"""
Pure-Python EXIF GPS extraction and lossless, deterministic GPS metadata stripping
for JPEG (EXIF APP1 + XMP APP1) and PNG (eXIf / XMP chunks).

Zero external dependencies so CI and local builds don't need Pillow/piexif.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import struct
from pathlib import Path
from typing import Optional, Tuple

_EXIF_PREFIX = b"Exif\x00\x00"
_XMP_PREFIX = b"http://ns.adobe.com/xap/1.0/\x00"
_PNG_SIG = b"\x89PNG\r\n\x1a\n"

# TIFF type byte sizes: 1=BYTE, 2=ASCII, 3=SHORT, 4=LONG, 5=RATIONAL,
# 6=SBYTE, 7=UNDEFINED, 8=SSHORT, 9=SLONG, 10=SRATIONAL, 11=FLOAT, 12=DOUBLE
_TIFF_TYPE_SIZE = {
    1: 1,
    2: 1,
    3: 2,
    4: 4,
    5: 8,
    6: 1,
    7: 1,
    8: 2,
    9: 4,
    10: 8,
    11: 4,
    12: 8,
}

_XMP_LOC_TAG = rb"(?:exif:GPS[A-Za-z0-9_]*|photoshop:(?:City|State|Country)|Iptc4xmpCore:(?:Location|Sublocation|CountryCode))"
_XMP_GPS_ATTR_RE = re.compile(rb"\s+" + _XMP_LOC_TAG + rb'="[^"]*"')
_XMP_GPS_ELEM_RE = re.compile(rb"<(" + _XMP_LOC_TAG + rb")\b[^>]*>.*?</\1>", re.DOTALL)


def _iter_jpeg_segments(data: bytes):
    """Yield (marker, payload_bytes, seg_start, seg_end) for JPEG segments before SOS."""
    if len(data) < 2 or data[0:2] != b"\xff\xd8":
        return
    pos = 2
    n = len(data)
    while pos < n:
        if data[pos] != 0xFF:
            break
        # Skip fill 0xFF bytes
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = data[pos]
        pos += 1
        if marker == 0xD9:  # EOI
            break
        if marker == 0xDA:  # SOS — compressed scan data follows to EOF
            break
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:  # standalone markers
            continue
        if pos + 2 > n:
            break
        seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
        if seg_len < 2 or pos + seg_len > n:
            break
        seg_start = pos - 2
        payload = data[pos + 2 : pos + seg_len]
        seg_end = pos + seg_len
        yield marker, payload, seg_start, seg_end
        pos = seg_end


def _parse_tiff_header(tiff: bytes) -> Optional[Tuple[str, int]]:
    if len(tiff) < 8:
        return None
    if tiff[0:2] == b"II":
        endian = "<"
    elif tiff[0:2] == b"MM":
        endian = ">"
    else:
        return None
    magic, ifd0_off = struct.unpack(endian + "HI", tiff[2:8])
    if magic != 42 or ifd0_off + 2 > len(tiff):
        return None
    return endian, ifd0_off


def _read_rationals(tiff: bytes, endian: str, off: int, count: int) -> Optional[list[float]]:
    if off < 0 or off + count * 8 > len(tiff):
        return None
    vals = []
    for i in range(count):
        num, den = struct.unpack(endian + "II", tiff[off + i * 8 : off + (i + 1) * 8])
        if den == 0:
            return None
        vals.append(num / den)
    return vals


def _extract_tiff_gps(tiff: bytes) -> Optional[Tuple[float, float]]:
    """Return (lat, lon) in decimal degrees from a TIFF/EXIF block's GPS IFD, or None."""
    hdr = _parse_tiff_header(tiff)
    if not hdr:
        return None
    endian, ifd0_off = hdr
    num_entries = struct.unpack(endian + "H", tiff[ifd0_off : ifd0_off + 2])[0]
    gps_off = None
    for i in range(num_entries):
        eoff = ifd0_off + 2 + i * 12
        if eoff + 12 > len(tiff):
            break
        tag, typ, cnt, val_or_off = struct.unpack(endian + "HHII", tiff[eoff : eoff + 12])
        if tag == 0x8825:  # GPSInfo IFD pointer
            gps_off = val_or_off
            break
    if gps_off is None or gps_off + 2 > len(tiff):
        return None

    gps_entries = struct.unpack(endian + "H", tiff[gps_off : gps_off + 2])[0]
    lat_ref = lon_ref = None
    lat_dms = lon_dms = None
    for i in range(gps_entries):
        eoff = gps_off + 2 + i * 12
        if eoff + 12 > len(tiff):
            break
        tag, typ, cnt, val_or_off = struct.unpack(endian + "HHII", tiff[eoff : eoff + 12])
        raw_val = tiff[eoff + 8 : eoff + 12]
        if tag == 0x0001 and typ == 2 and cnt >= 1:
            lat_ref = raw_val[0:1].decode("ascii", errors="ignore").upper()
        elif tag == 0x0003 and typ == 2 and cnt >= 1:
            lon_ref = raw_val[0:1].decode("ascii", errors="ignore").upper()
        elif tag == 0x0002 and typ == 5 and cnt == 3:
            lat_dms = _read_rationals(tiff, endian, val_or_off, 3)
        elif tag == 0x0004 and typ == 5 and cnt == 3:
            lon_dms = _read_rationals(tiff, endian, val_or_off, 3)

    if not (lat_dms and lon_dms and lat_ref in ("N", "S") and lon_ref in ("E", "W")):
        return None
    lat = lat_dms[0] + lat_dms[1] / 60.0 + lat_dms[2] / 3600.0
    lon = lon_dms[0] + lon_dms[1] / 60.0 + lon_dms[2] / 3600.0
    if lat_ref == "S":
        lat = -lat
    if lon_ref == "W":
        lon = -lon
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    if abs(lat) < 1e-6 and abs(lon) < 1e-6:
        return None
    return round(lat, 6), round(lon, 6)


def extract_jpeg_gps(source: Path | bytes) -> Optional[Tuple[float, float]]:
    """Return (lat, lon) in decimal degrees from a JPEG's EXIF GPS IFD, or None."""
    data = source.read_bytes() if isinstance(source, Path) else source
    for marker, payload, _, _ in _iter_jpeg_segments(data):
        if marker != 0xE1 or not payload.startswith(_EXIF_PREFIX):
            continue
        gps = _extract_tiff_gps(payload[len(_EXIF_PREFIX) :])
        if gps is not None:
            return gps
    return None


def extract_png_gps(source: Path | bytes) -> Optional[Tuple[float, float]]:
    """Return (lat, lon) in decimal degrees from a PNG's eXIf chunk, or None."""
    data = source.read_bytes() if isinstance(source, Path) else source
    if not data.startswith(_PNG_SIG):
        return None
    pos = len(_PNG_SIG)
    n = len(data)
    while pos + 12 <= n:
        chunk_len = struct.unpack(">I", data[pos : pos + 4])[0]
        chunk_type = data[pos + 4 : pos + 8]
        chunk_end = pos + 12 + chunk_len
        if chunk_end > n:
            return None
        if chunk_type == b"eXIf":
            gps = _extract_tiff_gps(data[pos + 8 : pos + 8 + chunk_len])
            if gps is not None:
                return gps
        pos = chunk_end
    return None


def extract_image_gps(path: Path) -> Optional[Tuple[float, float]]:
    """Return (lat, lon) from a JPEG or PNG image's EXIF GPS metadata, or None."""
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        return extract_jpeg_gps(path)
    if ext == ".png":
        return extract_png_gps(path)
    return None


def _read_tiff_ascii(tiff: bytes, eoff: int, cnt: int, val_or_off: int) -> Optional[str]:
    if cnt <= 0:
        return None
    if cnt <= 4:
        raw = tiff[eoff + 8 : eoff + 8 + cnt]
    else:
        if val_or_off < 0 or val_or_off + cnt > len(tiff):
            return None
        raw = tiff[val_or_off : val_or_off + cnt]
    text = raw.split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
    return text or None


def _parse_offset_str(raw: Optional[str]) -> Optional[timezone]:
    if not raw:
        return None
    m = re.fullmatch(r"([+-])(\d{2}):?(\d{2})", raw.strip())
    if not m:
        return None
    sign = 1 if m.group(1) == "+" else -1
    hours, mins = int(m.group(2)), int(m.group(3))
    if hours > 14 or mins >= 60:
        return None
    return timezone(timedelta(minutes=sign * (hours * 60 + mins)))


def _extract_tiff_datetime(tiff: bytes) -> Optional[Tuple[datetime, bool]]:
    """Return (datetime, has_explicit_offset) from a TIFF/EXIF block, or None.

    Prefers ExifIFD DateTimeOriginal (0x9003) / DateTimeDigitized (0x9004) over
    IFD0 DateTime (0x0132). When an EXIF OffsetTime* tag (0x9010-0x9012) is
    present, attaches that timezone and returns has_explicit_offset=True.
    """
    hdr = _parse_tiff_header(tiff)
    if not hdr:
        return None
    endian, ifd0_off = hdr
    num_entries = struct.unpack(endian + "H", tiff[ifd0_off : ifd0_off + 2])[0]
    exif_off = None
    dt_ifd0: Optional[str] = None
    for i in range(num_entries):
        eoff = ifd0_off + 2 + i * 12
        if eoff + 12 > len(tiff):
            break
        tag, typ, cnt, val_or_off = struct.unpack(endian + "HHII", tiff[eoff : eoff + 12])
        if tag == 0x8769:  # ExifIFD pointer
            exif_off = val_or_off
        elif tag == 0x0132 and typ == 2:  # DateTime
            dt_ifd0 = _read_tiff_ascii(tiff, eoff, cnt, val_or_off)

    dt_orig: Optional[str] = None
    dt_dig: Optional[str] = None
    off_orig: Optional[str] = None
    off_dig: Optional[str] = None
    off_main: Optional[str] = None
    if exif_off is not None and exif_off + 2 <= len(tiff):
        exif_entries = struct.unpack(endian + "H", tiff[exif_off : exif_off + 2])[0]
        for i in range(exif_entries):
            eoff = exif_off + 2 + i * 12
            if eoff + 12 > len(tiff):
                break
            tag, typ, cnt, val_or_off = struct.unpack(endian + "HHII", tiff[eoff : eoff + 12])
            if typ != 2:
                continue
            if tag == 0x9003:  # DateTimeOriginal
                dt_orig = _read_tiff_ascii(tiff, eoff, cnt, val_or_off)
            elif tag == 0x9004:  # DateTimeDigitized
                dt_dig = _read_tiff_ascii(tiff, eoff, cnt, val_or_off)
            elif tag == 0x9011:  # OffsetTimeOriginal
                off_orig = _read_tiff_ascii(tiff, eoff, cnt, val_or_off)
            elif tag == 0x9012:  # OffsetTimeDigitized
                off_dig = _read_tiff_ascii(tiff, eoff, cnt, val_or_off)
            elif tag == 0x9010:  # OffsetTime
                off_main = _read_tiff_ascii(tiff, eoff, cnt, val_or_off)

    for dt_raw, off_raw in (
        (dt_orig, off_orig or off_main),
        (dt_dig, off_dig or off_main),
        (dt_ifd0, off_main),
    ):
        if not dt_raw:
            continue
        parsed: Optional[datetime] = None
        for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                parsed = datetime.strptime(dt_raw[:19], fmt)
                break
            except ValueError:
                continue
        if parsed is not None:
            tz = _parse_offset_str(off_raw)
            if tz is not None:
                return parsed.replace(tzinfo=tz), True
            return parsed, False
    return None


def extract_jpeg_datetime(source: Path | bytes) -> Optional[Tuple[datetime, bool]]:
    """Return (datetime, has_explicit_offset) from a JPEG's EXIF block, or None."""
    data = source.read_bytes() if isinstance(source, Path) else source
    for marker, payload, _, _ in _iter_jpeg_segments(data):
        if marker != 0xE1 or not payload.startswith(_EXIF_PREFIX):
            continue
        res = _extract_tiff_datetime(payload[len(_EXIF_PREFIX) :])
        if res is not None:
            return res
    return None


def extract_png_datetime(source: Path | bytes) -> Optional[Tuple[datetime, bool]]:
    """Return (datetime, has_explicit_offset) from a PNG's eXIf chunk, or None."""
    data = source.read_bytes() if isinstance(source, Path) else source
    if not data.startswith(_PNG_SIG):
        return None
    pos = len(_PNG_SIG)
    n = len(data)
    while pos + 12 <= n:
        chunk_len = struct.unpack(">I", data[pos : pos + 4])[0]
        chunk_type = data[pos + 4 : pos + 8]
        chunk_end = pos + 12 + chunk_len
        if chunk_end > n:
            return None
        if chunk_type == b"eXIf":
            res = _extract_tiff_datetime(data[pos + 8 : pos + 8 + chunk_len])
            if res is not None:
                return res
        pos = chunk_end
    return None


def extract_image_datetime(path: Path) -> Optional[Tuple[datetime, bool]]:
    """Return (datetime, has_explicit_offset) from a JPEG or PNG's EXIF metadata, or None."""
    ext = path.suffix.lower()
    if ext in (".jpg", ".jpeg"):
        return extract_jpeg_datetime(path)
    if ext == ".png":
        return extract_png_datetime(path)
    return None


def _strip_tiff_gps(tiff: bytes) -> Tuple[bytes, bool]:
    """Remove GPSInfo (0x8825) from IFD0 and zero the GPS IFD and its values in place."""
    hdr = _parse_tiff_header(tiff)
    if not hdr:
        return tiff, False
    endian, ifd0_off = hdr
    num_entries = struct.unpack(endian + "H", tiff[ifd0_off : ifd0_off + 2])[0]
    if ifd0_off + 2 + num_entries * 12 + 4 > len(tiff):
        return tiff, False

    gps_idx = None
    gps_off = None
    for i in range(num_entries):
        eoff = ifd0_off + 2 + i * 12
        tag, typ, cnt, val_or_off = struct.unpack(endian + "HHII", tiff[eoff : eoff + 12])
        if tag == 0x8825:
            gps_idx = i
            gps_off = val_or_off
            break
    if gps_idx is None:
        return tiff, False

    buf = bytearray(tiff)

    # Zero out the GPS IFD and any out-of-line values it references
    if gps_off is not None and gps_off + 2 <= len(buf):
        gps_entries = struct.unpack(endian + "H", buf[gps_off : gps_off + 2])[0]
        gps_end = min(len(buf), gps_off + 2 + gps_entries * 12 + 4)
        for i in range(gps_entries):
            eoff = gps_off + 2 + i * 12
            if eoff + 12 > len(buf):
                break
            _, typ, cnt, val_or_off = struct.unpack(endian + "HHII", buf[eoff : eoff + 12])
            byte_len = _TIFF_TYPE_SIZE.get(typ, 0) * cnt
            if byte_len > 4 and 0 <= val_or_off and val_or_off + byte_len <= len(buf):
                buf[val_or_off : val_or_off + byte_len] = b"\x00" * byte_len
        buf[gps_off:gps_end] = b"\x00" * (gps_end - gps_off)

    # Remove the 0x8825 entry from IFD0 while preserving buffer size and all other offsets
    entry_start = ifd0_off + 2 + gps_idx * 12
    tail_start = entry_start + 12
    tail_end = ifd0_off + 2 + num_entries * 12 + 4  # includes 4-byte next_ifd pointer
    buf[entry_start : tail_end - 12] = buf[tail_start:tail_end]
    buf[tail_end - 12 : tail_end] = b"\x00" * 12
    struct.pack_into(endian + "H", buf, ifd0_off, num_entries - 1)
    return bytes(buf), True


def strip_jpeg_gps(data: bytes) -> Tuple[bytes, bool]:
    """Losslessly and deterministically strip EXIF GPS and XMP GPS tags from a JPEG."""
    if len(data) < 2 or data[0:2] != b"\xff\xd8":
        return data, False

    out = bytearray()
    last_pos = 0
    changed = False

    for marker, payload, seg_start, seg_end in _iter_jpeg_segments(data):
        if marker != 0xE1:
            continue
        new_payload = None
        if payload.startswith(_EXIF_PREFIX):
            new_tiff, mod = _strip_tiff_gps(payload[len(_EXIF_PREFIX) :])
            if mod:
                new_payload = _EXIF_PREFIX + new_tiff
        elif payload.startswith(_XMP_PREFIX):
            xmp = payload[len(_XMP_PREFIX) :]
            cleaned = _XMP_GPS_ELEM_RE.sub(b"", xmp)
            cleaned = _XMP_GPS_ATTR_RE.sub(b"", cleaned)
            if cleaned != xmp:
                new_payload = _XMP_PREFIX + cleaned

        if new_payload is not None:
            out.extend(data[last_pos:seg_start])
            out.extend(b"\xff\xe1")
            out.extend(struct.pack(">H", len(new_payload) + 2))
            out.extend(new_payload)
            last_pos = seg_end
            changed = True

    if not changed:
        return data, False
    out.extend(data[last_pos:])
    return bytes(out), True


def strip_png_exif(data: bytes) -> Tuple[bytes, bool]:
    """Losslessly drop PNG eXIf chunks and XMP chunks containing GPS metadata."""
    if not data.startswith(_PNG_SIG):
        return data, False
    out = bytearray(_PNG_SIG)
    pos = len(_PNG_SIG)
    n = len(data)
    changed = False
    while pos + 12 <= n:
        chunk_len = struct.unpack(">I", data[pos : pos + 4])[0]
        chunk_type = data[pos + 4 : pos + 8]
        chunk_end = pos + 12 + chunk_len
        if chunk_end > n:
            return data, False
        chunk_data = data[pos + 8 : pos + 8 + chunk_len]
        drop = False
        if chunk_type == b"eXIf":
            drop = True
        elif chunk_type in (b"iTXt", b"tEXt", b"zTXt") and b"GPS" in chunk_data:
            drop = True
        if drop:
            changed = True
        else:
            out.extend(data[pos:chunk_end])
        pos = chunk_end
    return (bytes(out), True) if changed else (data, False)


def strip_image_gps_file(path: Path) -> bool:
    """Strip GPS metadata from a JPEG or PNG file in place. Returns True if modified."""
    ext = path.suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png"):
        return False
    data = path.read_bytes()
    if ext in (".jpg", ".jpeg"):
        new_data, changed = strip_jpeg_gps(data)
    else:
        new_data, changed = strip_png_exif(data)
    if changed:
        path.write_bytes(new_data)
    return changed
