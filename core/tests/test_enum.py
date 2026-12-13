from IRS import BinaryReader, EnumField
from IRS.buffers import BinaryWriter
from Structures.Tiful.tiful_to_dtu import E_doron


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


