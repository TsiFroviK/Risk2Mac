using System;
using System.Collections;
using System.Collections.Generic;
using System.Reflection;
using Rewired;
using RoR2;
using RoR2.UI;
using UnityEngine;

namespace RoR2Arm64
{
    // Glyphs keys its stock sprite table by device name and physical element ID.
    // The unknown Xbox and the GameController bridge use the same raw layout.
    public sealed class MacGlyphCompatibility : MonoBehaviour
    {
        private static MacGlyphCompatibility instance;
        private readonly HashSet<Joystick> inspected = new HashSet<Joystick>();
        private float nextScan;
        private bool failed;

        public static void InstallIfRequested()
        {
            if (Application.platform != RuntimePlatform.OSXPlayer || !ManagedSoloBootstrap.IsRequested() || instance) return;
            var owner = new GameObject("RoR2 Mac Controller Glyph Compatibility");
            UnityEngine.Object.DontDestroyOnLoad(owner);
            instance = owner.AddComponent<MacGlyphCompatibility>();
        }

        private void Update()
        {
            if (failed || !ReInput.isReady || !RoR2Application.loadFinished || Time.realtimeSinceStartup < nextScan) return;
            nextScan = Time.realtimeSinceStartup + 0.5f;
            try
            {
                bool changed = false;
                foreach (Joystick joystick in ReInput.controllers.Joysticks)
                {
                    bool dualSense = string.Equals(joystick.name, "Risk2Mac DualSense", StringComparison.Ordinal);
                    if (joystick.hardwareTypeGuid != Guid.Empty || joystick.axisCount < 8 || joystick.buttonCount < 15 ||
                        (!dualSense &&
                         !string.Equals(joystick.name, "Risk2Mac 8BitDo Ultimate 2", StringComparison.Ordinal) &&
                         !string.Equals(joystick.name, "Microsoft Xbox Wireless Controller", StringComparison.OrdinalIgnoreCase) &&
                         !string.Equals(joystick.name, "Xbox Wireless Controller", StringComparison.OrdinalIgnoreCase)) ||
                        inspected.Contains(joystick)) continue;
                    changed |= AddAliases(joystick, dualSense);
                    inspected.Add(joystick);
                }
                if (changed)
                {
                    MPEventSystem.RefreshAllControllerGlyphs();
                    if (InputBindingDisplayController.onBindingsChanged != null) InputBindingDisplayController.onBindingsChanged();
                }
            }
            catch (Exception exception)
            {
                failed = true;
                Debug.LogWarning("MAC_XBOX_GLYPHS_UNAVAILABLE: " + exception.GetType().Name + ": " + exception.Message);
            }
        }

        private static bool AddAliases(Joystick joystick, bool dualSense)
        {
            Type keyType = typeof(Glyphs).GetNestedType("GlyphKey", BindingFlags.NonPublic);
            FieldInfo mapField = typeof(Glyphs).GetField("glyphMap", BindingFlags.NonPublic | BindingFlags.Static);
            if (keyType == null || mapField == null) throw new MissingMemberException("Expected shipped Glyphs table not found");
            ConstructorInfo constructor = keyType.GetConstructor(new Type[] { typeof(string), typeof(int) });
            IDictionary table = mapField.GetValue(null) as IDictionary;
            if (constructor == null || table == null) throw new InvalidOperationException("Unexpected shipped Glyphs table shape");

            // Reuse the game's stock Xbox and DualSense glyphs.
            // Resolve every source and physical ID before adding any aliases.
            string sourceName = dualSense ? DefaultControllerMaps.dualSenseController : DefaultControllerMaps.xboxOneControllerName;
            var aliases = new Dictionary<int, string>();
            for (int axis = 0; axis < 6; axis++)
                aliases.Add(ElementId(joystick, ControllerElementType.Axis, axis), ReadOriginal(table, constructor, sourceName, axis));
            int[] rawButtons = { 0, 1, 3, 4, 6, 7, 10, 11, 13, 14 };
            int leftClick = dualSense ? 16 : 14;
            int[] originalButtons = { 6, 7, 8, 9, 10, 11, 12, 13, leftClick, leftClick + 1 };
            for (int i = 0; i < rawButtons.Length; i++)
                aliases.Add(ElementId(joystick, ControllerElementType.Button, rawButtons[i]), ReadOriginal(table, constructor, sourceName, originalButtons[i]));

            // The stock lookup has no axis-half key. A two-arrow glyph describes
            // each shared D-pad axis without falsely labelling both halves alike.
            int up = dualSense ? 18 : 16; // Stock IDs are ordered up, right, down, left.
            aliases.Add(ElementId(joystick, ControllerElementType.Axis, 6),
                ReadOriginal(table, constructor, sourceName, up + 3) + ReadOriginal(table, constructor, sourceName, up + 1));
            aliases.Add(ElementId(joystick, ControllerElementType.Axis, 7),
                ReadOriginal(table, constructor, sourceName, up) + ReadOriginal(table, constructor, sourceName, up + 2));

            int added = 0;
            foreach (KeyValuePair<int, string> alias in aliases)
            {
                object key = constructor.Invoke(new object[] { joystick.name, alias.Key });
                if (table.Contains(key)) continue; // Preserve an existing/custom glyph.
                table.Add(key, alias.Value);
                added++;
            }
            string source = dualSense ? "DualSense" : "Xbox";
            string marker = joystick.name.StartsWith("Risk2Mac ", StringComparison.Ordinal) ? "MAC_GAMEPAD_GLYPHS" : "MAC_XBOX_GLYPHS";
            Debug.Log(marker + ": name=" + joystick.name + " aliases=" + added + " source=original " + source + " sprites");
            return added > 0;
        }

        private static string ReadOriginal(IDictionary table, ConstructorInfo constructor, string sourceName, int originalId)
        {
            object key = constructor.Invoke(new object[] { sourceName, originalId });
            string glyph = table[key] as string;
            if (string.IsNullOrEmpty(glyph)) throw new InvalidOperationException("Missing original " + sourceName + " glyph " + originalId);
            return glyph;
        }

        private static int ElementId(Joystick joystick, ControllerElementType type, int rawIndex)
        {
            if (type == ControllerElementType.Axis)
            {
                foreach (ControllerElementIdentifier element in joystick.AxisElementIdentifiers)
                    if (joystick.GetAxisIndexById(element.id) == rawIndex) return element.id;
            }
            else
            {
                foreach (ControllerElementIdentifier element in joystick.ButtonElementIdentifiers)
                    if (joystick.GetButtonIndexById(element.id) == rawIndex) return element.id;
            }
            throw new InvalidOperationException("Missing glyph element " + type + " " + rawIndex);
        }
    }
}
