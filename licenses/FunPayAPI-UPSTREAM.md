FunPayAPI source bundled in this project
========================================

Upstream: https://github.com/NightStrang6r/FunPayVertex
Release tag: v0.1.7-new-API
Commit: e2be4c27ecd6e9d23ca9a0516140bae04c154589
Source directory: FunPayAPI/
License: GNU General Public License, version 3 (GPL-3.0)

The bundled client keeps additional cookies received from FunPay responses
and sends them on subsequent requests. This is required for the current
FunPay session flow. See FunPayAPI/account.py for the implementation.

The upstream license text is provided in FunPayAPI-GPL-3.0.txt.
