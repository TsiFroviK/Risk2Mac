using System;
using System.Runtime.InteropServices;
using UnityEngine;

namespace RoR2Arm64.Input
{
    // Expose supported GameController devices through Rewired's Unity joystick
    // backend so the normal assignment, control maps and rebinding still apply.
    public static class MacGamepadInput
    {
        public const string DualSense = "Risk2Mac DualSense";
        public const string Ultimate2 = "Risk2Mac 8BitDo Ultimate 2";
        private const int SlotCount = 16;

        [StructLayout(LayoutKind.Sequential)]
        private struct NativeGamepad
        {
            public IntPtr identity;
            public int family;
            public float lx, ly, rx, ry, lt, rt, dx, dy;
            public uint buttons;
        }

        [DllImport("RoR2MacDpad", CallingConvention = CallingConvention.Cdecl)]
        private static extern int ror2_mac_gamepads([Out] NativeGamepad[] states, int capacity);

        private static readonly NativeGamepad[] polled = new NativeGamepad[SlotCount];
        private static readonly IntPtr[] published = new IntPtr[SlotCount];
        private static NativeGamepad[] slots = new NativeGamepad[SlotCount];
        private static NativeGamepad[] nextSlots = new NativeGamepad[SlotCount];
        private static string[] combinedNames;
        private static int frame = -1;
        private static bool failed;

        public static bool IsNativeGamepadName(string name) { return name == DualSense || name == Ultimate2; }

        public static string[] GetJoystickNames()
        {
            Refresh();
            // Rewired refreshes its device list less often than it polls input.
            // Keep returning neutral for a published slot after its pad leaves.
            for (int i = 0; i < slots.Length; i++) published[i] = slots[i].identity;
            return combinedNames ?? UnityEngine.Input.GetJoystickNames();
        }

        public static bool TryReadAxis(int joystickId, int axis, out float value)
        {
            value = 0;
            Refresh();
            int index = joystickId - 1;
            if ((uint)index >= SlotCount || published[index] == IntPtr.Zero) return false;
            NativeGamepad pad = slots[index];
            if (!Application.isFocused || pad.identity != published[index]) return true;
            switch (axis)
            {
                case 0: value = pad.lx; break;
                case 1: value = -pad.ly; break;
                case 2: value = pad.rx; break;
                case 3: value = -pad.ry; break;
                case 4: value = pad.lt; break;
                case 5: value = pad.rt; break;
                case 6: value = pad.dx; break;
                case 7: value = -pad.dy; break;
            }
            return true;
        }

        public static bool TryReadButton(int joystickId, int button, out bool value)
        {
            value = false;
            Refresh();
            int index = joystickId - 1;
            if ((uint)index >= SlotCount || published[index] == IntPtr.Zero) return false;
            value = Application.isFocused && button >= 0 && button < 20 &&
                slots[index].identity == published[index] && (slots[index].buttons & (1u << button)) != 0;
            return true;
        }

        private static void Refresh()
        {
            if (failed || Application.platform != RuntimePlatform.OSXPlayer || Time.frameCount == frame) return;
            frame = Time.frameCount;
            combinedNames = null;
            int count;
            try { count = ror2_mac_gamepads(polled, SlotCount); }
            catch (Exception exception)
            {
                failed = true;
                Array.Clear(slots, 0, slots.Length);
                Debug.LogWarning("RISK2MAC_GAMECONTROLLER_UNAVAILABLE: " + exception.Message);
                return;
            }
            if (count <= 0 || count > SlotCount)
            {
                Array.Clear(slots, 0, slots.Length);
                return;
            }

            string[] original = UnityEngine.Input.GetJoystickNames();
            if (original.Length > SlotCount)
            {
                Array.Clear(slots, 0, slots.Length);
                return;
            }
            var names = new string[SlotCount];
            for (int i = 0; i < names.Length; i++) names[i] = i < original.Length ? original[i] : string.Empty;
            Array.Clear(nextSlots, 0, nextSlots.Length);
            int length = original.Length;
            for (int i = 0; i < count; i++)
            {
                NativeGamepad pad = polled[i];
                if (pad.identity == IntPtr.Zero || (pad.family != 1 && pad.family != 2)) continue;
                int previous = Array.FindIndex(slots, state => state.identity == pad.identity);
                int index = PickSlot(names, previous, pad.family, count);
                if (index < 0) continue;
                names[index] = pad.family == 1 ? DualSense : Ultimate2;
                nextSlots[index] = pad;
                length = Math.Max(length, index + 1);
                if (previous != index)
                    Debug.Log("RISK2MAC_GAMECONTROLLER_SLOT: " + names[index] + " joystick=" + (index + 1));
            }
            // macOS may publish the same Ultimate 2 once through GameController
            // and again as the D-Input device '... Controller for PC'. Only hide
            // that second alias when one normalized device already replaced the
            // primary Unity entry and the two different names are present.
            int ultimatePads = 0;
            for (int i = 0; i < count; i++)
                if (polled[i].family == 2) ultimatePads++;
            if (ultimatePads == 1)
            {
                bool replacedPrimary = false;
                for (int i = 0; i < original.Length; i++)
                    if (nextSlots[i].family == 2 && IsRawFamily(original[i], 2) && !IsUltimate2PcAlias(original[i]))
                        replacedPrimary = true;
                if (replacedPrimary)
                    for (int i = 0; i < original.Length; i++)
                        if (nextSlots[i].family == 0 && IsUltimate2PcAlias(original[i])) names[i] = string.Empty;
            }

            NativeGamepad[] oldSlots = slots;
            slots = nextSlots;
            nextSlots = oldSlots;
            Array.Resize(ref names, length);
            combinedNames = names;
        }

        private static int PickSlot(string[] names, int previous, int family, int count)
        {
            int raw = -1;
            if (previous >= 0 && IsRawFamily(names[previous], family))
            {
                if (!IsUltimate2PcAlias(names[previous])) return previous;
                raw = previous;
            }
            // Reuse an existing Unity entry in preference to creating a second
            // controller. Match only names specific to these two families.
            for (int index = 0; index < names.Length; index++)
            {
                if (!IsRawFamily(names[index], family) || (index != previous && HasConnectedOwner(index, count))) continue;
                if (!IsUltimate2PcAlias(names[index])) return index;
                if (raw < 0) raw = index;
            }
            if (raw >= 0) return raw;
            if (previous >= 0 && string.IsNullOrEmpty(names[previous])) return previous;
            for (int index = 0; index < names.Length; index++)
                if (string.IsNullOrEmpty(names[index]) && !HasConnectedOwner(index, count))
                    return index;
            return -1;
        }

        private static bool HasConnectedOwner(int index, int count)
        {
            IntPtr owner = slots[index].identity;
            return owner != IntPtr.Zero && Array.FindIndex(polled, 0, count, pad => pad.identity == owner) >= 0;
        }

        private static bool IsRawFamily(string name, int family)
        {
            if (family == 1) return SameName(name, "DualSense Wireless Controller") || SameName(name, "Sony DualSense");
            return SameName(name, "8BitDo Ultimate 2 Wireless") || SameName(name, "8BitDo Ultimate 2 Wireless Controller") ||
                SameName(name, "8BitDo Ultimate 2") || IsUltimate2PcAlias(name);
        }

        private static bool IsUltimate2PcAlias(string name)
        {
            return SameName(name, "8BitDo Ultimate 2 Controller for PC") ||
                SameName(name, "8BitDo Ultimate 2 Wireless Controller for PC");
        }
        private static bool SameName(string first, string second) { return string.Equals(first, second, StringComparison.OrdinalIgnoreCase); }
    }
}
