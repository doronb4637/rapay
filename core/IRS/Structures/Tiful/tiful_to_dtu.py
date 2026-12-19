from IRS import *
from enum import IntEnum, IntFlag

from dataclasses import dataclass

from IRS import Definition

#: 0x03 (MFD) has no layouts of its own: it speaks 0x02's (DTU's) IRS.
PAIRS = {0x03: 0x02}

""" Data Types """
@baseType(1)
class E_Flag(IntEnum):
    A = 0x00
    B = 0x01
    C = 0x02
    D = 0x04


@baseType(1)
class E_Boolean(IntEnum):
    FALSE = 0x00
    TRUE = 0x01


@baseType(1)
class E_Mode(IntEnum):
    FALSE = 0x00
    TRUE = 0x01
    TEST = 0x02


@baseType(1)
class E_Switch(IntEnum):
    OFF = 0x00
    INITIALIZING = 0x01
    READY = 0x02
    SCAN = 0x03


@baseType(1)
class E_State(IntEnum):
    OFF = 0x00
    MAINTENANCE = 0x01
    BATTLE = 0x02
    SPECIAL = 0x03


@baseType(1)
class S_Area(BitField):
    fr: E_Mode = 2
    fl: E_Mode = 2
    br: E_Mode = 2
    bl: E_Mode = 2

@baseType(1)
class E_doron(IntFlag):
    d = 0x0001
    o = 0x0002
    r = 0x0004
    n = 0x0008


@baseType(1)
class E_Ram(IntFlag):
    NO_PC = 0        # b0000
    FR_PC = 0x01     # b0001
    FL_PC = 0x02     # b0010
    BR_PC = 0x04     # b0100
    BL_PC = 0x08     # b1000
    ALL_PC = 0x0F   # b1111


@baseType(1)
class E_DetectionType(IntEnum):
    UNKNOWN = 0x00
    AIR = 0x01
    SURFACE = 0x02
    CAR = 0x03
    BIKE = 0x04
    HUMAN = 0x05

class S_Point(Structure):
    North: int = UInt16
    East: int = UInt16
    Altitude: int = UInt16

""" Tiful Messages"""
@Definition(unitCode=0x01, opCode=0x0012)
class GeneralFlag(Message):
    Flag: E_Flag
    value: int = Byte


@Definition(unitCode=0x01, opCode=0x0001)
class ArrayOfAreas(Message):
    Len: int = Byte
    Areas: list[S_Area] = [S_Area, "Len"]


@Definition(unitCode=0x01, opCode=0x0036)
class ChangeDTUState(Message):
    requestedState: E_State


""" DTU Messages """
@Definition(unitCode=0x02, opCode=0x0011)
class GetGeneralFlag(Message):
    Flag: E_Flag


@Definition(unitCode=0x02, opCode=0x0012)
class SetGeneralFlag(Message):
    Flag: E_Flag
    value: int = Byte


@Definition(unitCode=0x02, opCode=0x3600)
class DtuStatus(Message):
    switchStatus: E_Switch
    state: E_State
    ram: E_Ram


@Definition(unitCode=0x02, opCode=0x3612)
class DtuVersion(Message):
    ver: [Byte] = [Byte, 9]


@Definition(unitCode=0x02, opCode=0x3620)
class Detection(Message):
    source: S_Point
    type: E_DetectionType
    onTarget: E_Boolean
    distance: int = UInt16
    seniority: int = UInt16


