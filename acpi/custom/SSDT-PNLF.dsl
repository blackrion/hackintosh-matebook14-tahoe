/*
 * SSDT-PNLF.dsl -- Darwin-only backlight device for XeGfxIntelFB OLED DPCD AUX brightness.
 *
 * Declares \_SB.PNLF with _HID "APP0002" (ApplePanel) and _CID "backlight" so XeGfxIntelFB's
 * XeGfxBacklight personality can attach and drive the EDO142 OLED via Intel DPCD AUX 0x340.
 * _STA returns 0x0B only under _OSI("Darwin"), leaving Windows 11 display stack untouched.
 *
 * OEM ID "XEGFX" / table id "PNLF" matches the golden baseline table byte-for-byte
 * (111 bytes, compiled with iasl).
 */
DefinitionBlock ("", "SSDT", 2, "XEGFX", "PNLF", 0x00000000)
{
    Scope (\_SB)
    {
        Device (PNLF)
        {
            Name (_HID, EisaId ("APP0002"))
            Name (_CID, "backlight")
            Name (_UID, 0x13)
            Method (_STA, 0, NotSerialized)
            {
                If (_OSI ("Darwin"))
                {
                    Return (0x0B)
                }

                Return (Zero)
            }
        }
    }
}
