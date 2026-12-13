"""`EnumField` on an `IntFlag`: any OR of members decodes and encodes."""
from enum import IntFlag

from core.IRS import BinaryReader, EnumField, baseType
from core.IRS.buffers import BinaryWriter


@baseType(1)
class E_doron(IntFlag):
    d = 0x0001
    o = 0x0002
    r = 0x0004
    n = 0x0008


def test_flag():
    helper = EnumField(E_doron)
    writer = BinaryWriter()
    reader = BinaryReader(b'\x07')
    d = E_doron.d
    o = E_doron.o
    r = E_doron.r
    dor = d | o
    helper.to_bytes(writer, dor)
    assert writer.buffer == b'\x03'
    assert helper.from_bytes(reader) == d | o | r


def test_flag2():
    helper = EnumField(E_doron)
    reader = BinaryReader(b'\x08')
    assert E_doron.n == helper.from_bytes(reader)


