// SSDT-BAT0.dsl -- Darwin-only ACPI hotpatch for HUAWEI MateBook 14 2024 (FLMH-XX-PCB)
//
// Why this is needed alongside ECEnabler.kext:
//   OEM DSDT wraps all battery/AC EC reads inside HWEC.ECRD(RefOf(FieldUnit)) -> DerefOf(Arg0).
//   1. macOS AppleACPIPlatform's ACPICA rejects DerefOf(RefOf(FieldUnit)), throwing exceptions on
//      BAT0._STA / _BIX / _BST and AC0._PSR (leaving BAT0._STA = 0x0B and BatteryInstalled = No).
//   2. HWEC.ECRD also forces ECAV = 1 before AppleACPIEC attaches (_REG(3,1)) and can abort before
//      releasing ECMT. Reading ECW1 fields directly relies on Field(..., Lock, Preserve) and
//      AppleACPIEC's own serialization without risking a leaked ECMT mutex.
//
// This SSDT runs ONLY under _OSI("Darwin") (Windows 11 transparently falls through to XSTA/XBIX/XBST/XPSR),
// and relies on ECEnabler 1.0.6 for multi-byte (16-bit) EC reads.
//
// Required renames inside DSDT-FLMH-SCOPE.aml (applied directly to DSDT because OpenCore processes
// ACPI -> Patch before ACPI -> Add):
//   BAT0._STA -> XSTA
//   BAT0._BIX -> XBIX
//   BAT0._BST -> XBST
//   AC0._PSR  -> XPSR
//   HWEC.LIDV -> XLID

DefinitionBlock ("", "SSDT", 2, "FLMH", "BAT0FIX", 0x00001001)
{
    External (_SB_.PC00.LPCB.HWEC, DeviceObj)
    External (_SB_.PC00.LPCB.HWEC.ECAV, IntObj)
    External (_SB_.PC00.LPCB.HWEC.LDST, FieldUnitObj)
    External (_SB_.PC00.LPCB.HWEC.XLID, MethodObj)
    External (_SB_.PC00.LPCB.HWEC.EPWS, FieldUnitObj)
    External (_SB_.PC00.LPCB.HWEC.EB0S, FieldUnitObj)
    External (_SB_.PC00.LPCB.HWEC.B0DV, FieldUnitObj)
    External (_SB_.PC00.LPCB.HWEC.B0DC, FieldUnitObj)
    External (_SB_.PC00.LPCB.HWEC.B0FC, FieldUnitObj)
    External (_SB_.PC00.LPCB.HWEC.B0CT, FieldUnitObj)
    External (_SB_.PC00.LPCB.HWEC.B0ST, FieldUnitObj)
    External (_SB_.PC00.LPCB.HWEC.B0CC, FieldUnitObj)
    External (_SB_.PC00.LPCB.HWEC.B0RC, FieldUnitObj)
    External (_SB_.PC00.LPCB.HWEC.B0VL, FieldUnitObj)
    External (_SB_.PC00.LPCB.HWEC.BAT0, DeviceObj)
    External (_SB_.PC00.LPCB.HWEC.BAT0.DVOT, IntObj)
    External (_SB_.PC00.LPCB.HWEC.BAT0.XSTA, MethodObj)
    External (_SB_.PC00.LPCB.HWEC.BAT0.XBIX, MethodObj)
    External (_SB_.PC00.LPCB.HWEC.BAT0.XBST, MethodObj)
    External (_SB_.AC0_, DeviceObj)
    External (_SB_.AC0_.XPSR, MethodObj)

    Scope (\_SB.AC0)
    {
        Method (_PSR, 0, NotSerialized)
        {
            If (!_OSI ("Darwin"))
            {
                If (CondRefOf (XPSR))
                {
                    Return (XPSR ())
                }
                Return (One)
            }

            If (\_SB.PC00.LPCB.HWEC.ECAV)
            {
                Return ((\_SB.PC00.LPCB.HWEC.EPWS & One))
            }

            Return (One)
        }
    }

    Scope (\_SB.PC00.LPCB.HWEC.BAT0)
    {
        Method (_STA, 0, NotSerialized)
        {
            If (!_OSI ("Darwin"))
            {
                If (CondRefOf (XSTA))
                {
                    Return (XSTA ())
                }
                Return (0x1F)
            }

            If (\_SB.PC00.LPCB.HWEC.ECAV)
            {
                If ((\_SB.PC00.LPCB.HWEC.EPWS & 0x02))
                {
                    Return (0x1F)
                }
                Return (0x0B)
            }

            // Built-in non-removable battery: report present before AppleACPIEC attaches
            Return (0x1F)
        }

        Method (XATW, 2, NotSerialized)
        {
            // Convert mAh (Arg0) to mWh using design voltage mV (Arg1)
            Local0 = (Arg0 * Arg1)
            Local1 = (Local0 / 0x03E8)
            Return (Local1)
        }

        Method (_BIX, 0, Serialized)
        {
            If (!_OSI ("Darwin"))
            {
                If (CondRefOf (XBIX))
                {
                    Return (XBIX ())
                }
            }

            Name (BPK1, Package (0x15)
            {
                One,
                Zero,
                0xFFFFFFFF,
                0xFFFFFFFF,
                One,
                0xFFFFFFFF,
                Zero,
                Zero,
                0x64,
                0x00017318,
                Zero,
                Zero,
                Zero,
                Zero,
                0x0100,
                0x40,
                "FLMH-BAT",
                "00000001",
                "LION",
                "HUAWEI",
                Zero
            })

            If (\_SB.PC00.LPCB.HWEC.ECAV)
            {
                Local1 = \_SB.PC00.LPCB.HWEC.B0DV
                Local2 = \_SB.PC00.LPCB.HWEC.B0DC
                Local3 = \_SB.PC00.LPCB.HWEC.B0FC
                Local4 = \_SB.PC00.LPCB.HWEC.B0CT

                If ((Local1 && (Local2 && Local3)))
                {
                    DVOT = Local1
                    Local5 = XATW (Local2, Local1)
                    Local6 = XATW (Local3, Local1)
                    BPK1 [0x02] = Local5
                    BPK1 [0x03] = Local6
                    BPK1 [0x05] = Local1
                    BPK1 [0x06] = ((Local6 * 0x0A) / 0x64)
                    BPK1 [0x07] = ((Local6 * 0x02) / 0x64)
                    BPK1 [0x08] = Local4
                    BPK1 [0x0A] = 0x251C
                    BPK1 [0x0B] = 0x0320
                }
            }

            Return (BPK1)
        }

        Method (_BST, 0, Serialized)
        {
            If (!_OSI ("Darwin"))
            {
                If (CondRefOf (XBST))
                {
                    Return (XBST ())
                }
            }

            Name (PKG1, Package (0x04)
            {
                0xFFFFFFFF,
                0xFFFFFFFF,
                0xFFFFFFFF,
                0xFFFFFFFF
            })

            If (\_SB.PC00.LPCB.HWEC.ECAV)
            {
                Local1 = \_SB.PC00.LPCB.HWEC.B0ST
                Local2 = \_SB.PC00.LPCB.HWEC.B0CC
                Local3 = \_SB.PC00.LPCB.HWEC.B0RC
                Local4 = \_SB.PC00.LPCB.HWEC.B0VL
                Local5 = \_SB.PC00.LPCB.HWEC.EB0S
                Local6 = \_SB.PC00.LPCB.HWEC.EPWS
                Local7 = \_SB.PC00.LPCB.HWEC.B0DV

                If ((Local7 == Zero))
                {
                    Local7 = DVOT
                }
                Else
                {
                    DVOT = Local7
                }

                // Battery state bitmask: 0x01=discharging, 0x02=charging, 0x04=critical
                Local0 = Zero
                If ((Local6 & One))
                {
                    If (((Local5 & 0x02) && ((0x40 & Local1) == Zero)))
                    {
                        Local0 |= 0x02
                    }
                    ElseIf (((0x40 & Local1) && (0x8000 & Local2)))
                    {
                        Local0 |= One
                    }
                }
                Else
                {
                    Local0 |= One
                }

                If ((0x0300 & Local1))
                {
                    Local0 |= 0x04
                }

                // Signed 16-bit current magnitude
                If ((Local2 >= 0x8000))
                {
                    Local2 = (0xFFFF - Local2)
                    Local2 += One
                }

                PKG1 [Zero] = Local0
                PKG1 [One] = XATW (Local2, Local7)
                PKG1 [0x02] = XATW (Local3, Local7)
                PKG1 [0x03] = Local4
            }

            Return (PKG1)
        }
    }

    Scope (\_SB.PC00.LPCB.HWEC)
    {
        Method (LIDV, 0, Serialized)
        {
            If (!_OSI ("Darwin"))
            {
                If (CondRefOf (XLID))
                {
                    Return (XLID ())
                }
                Return (One)
            }

            If (ECAV)
            {
                If ((LDST == Zero))
                {
                    Return (Zero)
                }
                Return (One)
            }

            // Default lid open before AppleACPIEC attaches
            Return (One)
        }
    }
}
