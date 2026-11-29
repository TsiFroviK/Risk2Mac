using System;
using RoR2;
using RoR2.UI;
using RoR2.UI.MainMenu;
using UnityEngine;

namespace Risk2Mac
{
    internal static class SteamFallbackNotice
    {
        internal static void Install()
        {
            if (!Application.isBatchMode)
                MainMenuController.OnMainMenuInitialised += OnMenuReady;
        }

        private static void OnMenuReady()
        {
            MainMenuController.OnMainMenuInitialised -= OnMenuReady;
            RoR2Application.onUpdate += Show;
        }

        private static void Show()
        {
            if (!RoR2Application.instance || !RoR2Application.instance.mainCanvas ||
                !RoR2Application.instance.mainCanvas.isActiveAndEnabled) return;

            bool russian = string.Equals(Language.currentLanguageName, "ru", StringComparison.OrdinalIgnoreCase);
            string title = russian ? "Steam недоступен" : "Steam unavailable";
            string detail = russian
                ? "Игра использует отдельный локальный профиль. Прогресс Steam будет доступен, когда вы войдёте в Steam и перезапустите игру."
                : "The game is using a separate local profile. To return to your Steam progress, sign in to Steam and relaunch the game.";

            try
            {
                // Let any dialog already on screen finish before showing this notice.
                if (DialogBoxManager.DialogBox(title, detail, CommonLanguageTokens.ok) == null) return;
                Debug.Log("RISK2MAC_STEAM_FALLBACK_NOTICE_SHOWN");
            }
            catch (Exception error)
            {
                Debug.LogWarning("RISK2MAC_STEAM_FALLBACK_NOTICE_FAILED: " + error);
            }
            RoR2Application.onUpdate -= Show;
        }
    }
}
