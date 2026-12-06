/*
 * SSDT-TPDX.dsl -- Expose Goodix GXTP7863 I2C0 Trackpad as a child of \_SB.PC00.I2C0 on macOS ONLY.
 *
 * Verified against OEM DSDT (HUAWEI MateBook 14 2024 FLMH-XX-PCB, BIOS 1.22):
 *   - OEM placed Device (TPD0) (_HID="GXTP7863", _CID="PNP0C50", HID2=1, BADR=0x5D, SPED=400kHz)
 *     directly under \_SB.PC00 instead of under \_SB.PC00.I2C0 (8086:7E78).
 *   - VoodooI2CControllerDriver::publishNubs() only iterates direct children of \_SB.PC00.I2C0
 *     in gIOACPIPlane.
 *
 * Creating \_SB.PC00.I2C0.TPDX exclusively under _OSI("Darwin") exposes the Goodix I2C-HID
 * touchpad in clean polling mode without modifying GNVS or affecting Windows 11.
 */
DefinitionBlock ("", "SSDT", 2, "FLMH", "TPDX", 0x00001000)
{
    External (_SB_.PC00.I2C0, DeviceObj)

    Scope (\_SB.PC00.I2C0)
    {
        Device (TPDX)
        {
            Name (_HID, "GXTP7863")
            Name (_CID, "PNP0C50")
            Name (_UID, One)
            Name (_S0W, 0x03)

            Method (_STA, 0, NotSerialized)
            {
                If (_OSI ("Darwin"))
                {
                    Return (0x0F)
                }

                Return (Zero)
            }

            Method (_CRS, 0, NotSerialized)
            {
                Name (SBFB, ResourceTemplate ()
                {
                    I2cSerialBusV2 (0x005D, ControllerInitiated, 0x00061A80,
                        AddressingMode7Bit, "\\_SB.PC00.I2C0",
                        0x00, ResourceConsumer, , Exclusive,
                        )
                })
                Return (SBFB)
            }

            Method (_DSM, 4, Serialized)
            {
                If ((Arg0 == ToUUID ("3cdff6f7-4267-4555-ad05-b30a3d8938de")))
                {
                    If ((Arg2 == Zero))
                    {
                        If ((Arg1 == One))
                        {
                            Return (Buffer (One)
                            {
                                0x03
                            })
                        }
                    }

                    If ((Arg2 == One))
                    {
                        Return (One)
                    }
                }

                Return (Buffer (One)
                {
                    0x00
                })
            }
        }
    }
}
