# SPDX-FileCopyrightText: 2027 The App Fair Project
# SPDX-License-Identifier: CC-BY-SA-4.0
"""Generate the submission review's symbolic accessors from localized resources."""

from collections import namedtuple

_LOCALES = ("en", "fr")
_MESSAGES = {
    "heading": ("iOS marketplace permissions", "Autorisations du marché iOS"),
    "disabled": ("iOS marketplace distribution disabled", "Distribution sur le marché iOS désactivée"),
    "pal_enabled": ("AltStore PAL enabled.", "AltStore PAL activé."),
    "pal_disabled": ("AltStore PAL disabled.", "AltStore PAL désactivé."),
    "unchanged": ("No changes to the reviewed iOS permissions or package metadata.",
                  "Aucune modification des autorisations iOS ou des métadonnées du paquet examiné."),
    "added": ("Added", "Ajout"),
    "removed": ("Removed", "Suppression"),
    "changed": ("Changed", "Modification"),
    "item": ("Apple ID", "Identifiant Apple"),
    "bundle": ("Bundle ID", "Identifiant du paquet"),
    "extension": ("Extension", "Extension"),
    "manifest": ("Privacy manifest", "Manifeste de confidentialité"),
}
_Strings = namedtuple("MarketplaceStrings", _MESSAGES)


def strings(locale):
    return _Strings(*(labels[_LOCALES.index(locale)] for labels in _MESSAGES.values()))
