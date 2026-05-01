"""
Модуль modbus_utils.py — базовые утилиты протокола Modbus RTU.

Содержит функции для:
  - вычисления контрольной суммы CRC-16 (Modbus) согласно стандарту.
  - упаковки/распаковки float32 в пару 16-битных регистров (big-endian).
  - формирования и проверки Modbus-кадров.

Все функции не имеют состояния и пригодны для использования как в Python-прототипе,
так и в качестве образца для реализации на C++.
"""

import struct


# ---------------------------------------------------------------------------
# Контрольная сумма CRC-16 (Modbus)
# ---------------------------------------------------------------------------

def calc_crc16(data: bytes) -> int:
    """
    Вычисление CRC-16 для Modbus RTU (полином 0xA001).

    Параметры:
        data – байтовая строка, для которой вычисляется CRC.

    Возвращает:
        16-битное значение CRC (целое).
    """
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc


# ---------------------------------------------------------------------------
# Упаковка / распаковка float32 в регистры Modbus (big‑endian)
# ---------------------------------------------------------------------------

def pack_float32(value: float) -> bytes:
    """
    Упаковывает float (IEEE 754) в 4 байта (big-endian), готовые
    к размещению в двух последовательных 16-битных регистрах Modbus.

    Возвращает:
        bytes длиной 4.
    """
    return struct.pack('>f', value)


def unpack_float32(data: bytes, offset: int) -> float:
    """
    Извлекает float32 из байтового массива начиная с позиции offset.
    Данные интерпретируются как big-endian.

    Параметры:
        data   – байтовый массив (обычно payload ответа Modbus).
        offset – смещение в байтах от начала data.

    Возвращает:
        float.
    """
    return struct.unpack('>f', data[offset:offset + 4])[0]


# ---------------------------------------------------------------------------
# Формирование и проверка кадров Modbus RTU
# ---------------------------------------------------------------------------

def build_request_frame(slave_addr: int, func_code: int, data: bytes) -> bytes:
    """
    Собирает полный кадр Modbus RTU:
      [slave_addr(1)] [func_code(1)] [data(N)] [CRC(2)]

    Параметры:
        slave_addr – адрес ведомого (1..247).
        func_code  – код функции (например, 0x03, 0x10).
        data       – байты данных (без адреса и CRC).

    Возвращает:
        Готовый кадр (bytes).
    """
    raw = bytes([slave_addr, func_code]) + data
    crc = calc_crc16(raw)
    # CRC добавляется в порядке little-endian (младший байт первым)
    return raw + struct.pack('<H', crc)


def parse_response_frame(data: bytes) -> tuple[int, int, bytes]:
    """
    Разбирает принятый кадр Modbus RTU, проверяет CRC.
    При ошибке CRC возбуждает ValueError.

    Параметры:
        data – принятый кадр (включая CRC).

    Возвращает:
        Кортеж (slave_addr, func_code, payload).
        payload — данные без адреса, функции и CRC.
    """
    if len(data) < 4:
        raise ValueError("Кадр слишком короткий")

    addr = data[0]
    func = data[1]
    # Последние 2 байта — CRC (little-endian)
    crc_received = struct.unpack('<H', data[-2:])[0]
    frame_without_crc = data[:-2]

    if calc_crc16(frame_without_crc) != crc_received:
        raise ValueError("Ошибка CRC — кадр отброшен")

    # payload: всё между байтом функции и CRC
    payload = data[2:-2]
    return addr, func, payload
