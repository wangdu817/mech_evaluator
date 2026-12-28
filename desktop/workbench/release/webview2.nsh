
!macro NSIS_HOOK_PREINSTALL
  ; T15 supplies a validated Microsoft x64 offline package at compile time.
  ; Extract only when Evergreen is absent, into a private NSIS temporary path.
  ReadRegStr $0 HKLM "SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" "pv"
  ${If} $0 == ""
    ReadRegStr $0 HKCU "SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" "pv"
  ${EndIf}
  ${If} $0 == ""
  ${OrIf} $0 == "0.0.0.0"
    InitPluginsDir
    SetOutPath "$PLUGINSDIR"
    File /oname=MicrosoftEdgeWebView2-x64.exe "$%RESPECTH_T15_WEBVIEW2%"
    ClearErrors
    ExecWait '"$PLUGINSDIR\MicrosoftEdgeWebView2-x64.exe" /silent /install' $0
    ${If} ${Errors}
    ${OrIf} $0 != 0
      SetErrorLevel 1
      Abort "Microsoft WebView2 offline installation failed. Ask your administrator to provision Evergreen x64."
    ${EndIf}
    SetOutPath "$INSTDIR"
  ${EndIf}
!macroend
