
#include <shobjidl.h>
#include <objbase.h>
#pragma comment(lib, "ole32.lib")
#pragma comment(lib, "uuid.lib")

int gate_choose_path(uintptr_t window, int kind, wchar_t *result, unsigned capacity) {
    const int folder = kind == 1 || kind == 4;
    HRESULT init = CoInitializeEx(NULL, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);
    if (FAILED(init)) return -1;
    IFileOpenDialog *dialog = NULL;
    IShellItem *selected = NULL;
    wchar_t *filename = NULL;
    int status = -1;
    HRESULT hr = CoCreateInstance(&CLSID_FileOpenDialog, NULL, CLSCTX_INPROC_SERVER,
                                  &IID_IFileOpenDialog, (void **)&dialog);
    if (FAILED(hr)) goto finish;
    FILEOPENDIALOGOPTIONS options = 0;
    hr = dialog->lpVtbl->GetOptions(dialog, &options);
    if (SUCCEEDED(hr)) hr = dialog->lpVtbl->SetOptions(dialog, options | FOS_FORCEFILESYSTEM |
        FOS_PATHMUSTEXIST | FOS_NOCHANGEDIR | FOS_DONTADDTORECENT | (folder ? FOS_PICKFOLDERS : FOS_FILEMUSTEXIST));
    if (FAILED(hr)) goto finish;
    const wchar_t *title = NULL;
    if (kind == 4) title = L"选择本机 Chemkin 安装目录";
    if (kind == 5) title = L"选择 Chemkin 反应器以定位安装";
    if (kind == 6) title = L"选择原生 Chemkin 气相机理";
    if (kind == 7) title = L"选择原生 Chemkin 数据文件";
    if (title && FAILED(dialog->lpVtbl->SetTitle(dialog, title))) goto finish;
    if (!folder) {
        COMDLG_FILTERSPEC selection = {L"ReSpecTh (.ptresult.zip)", L"*.ptresult.zip"};
        if (kind == 2) selection = (COMDLG_FILTERSPEC){L"ReSpecTh XML", L"*.xml"};
        if (kind == 3) selection = (COMDLG_FILTERSPEC){L"Cantera YAML", L"*.yaml;*.yml"};
        if (kind == 5) selection = (COMDLG_FILTERSPEC){L"Chemkin 反应器",
            L"CKReactorGenericClosed.exe;CKReactorGenericPSR.exe;CKReactorFreelyPropagatingFlame.exe;CKReactorBurnerStabilizedFlame.exe"};
        if (kind == 6) selection = (COMDLG_FILTERSPEC){L"Chemkin 机理", L"*.inp"};
        if (kind == 7) selection = (COMDLG_FILTERSPEC){L"Chemkin 数据", L"*.*"};
        if (FAILED(dialog->lpVtbl->SetFileTypes(dialog, 1, &selection))) goto finish;
    }
    hr = dialog->lpVtbl->Show(dialog, (HWND)window);
    if (hr == HRESULT_FROM_WIN32(ERROR_CANCELLED)) { status = 0; goto finish; }
    if (FAILED(hr) || FAILED(dialog->lpVtbl->GetResult(dialog, &selected)) ||
        FAILED(selected->lpVtbl->GetDisplayName(selected, SIGDN_FILESYSPATH, &filename))) goto finish;
    size_t length = wcslen(filename);
    if (length >= capacity) goto finish;
    memcpy(result, filename, (length + 1) * sizeof(wchar_t));
    status = (int)length;
finish:
    CoTaskMemFree(filename);
    if (selected) selected->lpVtbl->Release(selected);
    if (dialog) dialog->lpVtbl->Release(dialog);
    CoUninitialize();
    return status;
}

int gate_confirm_exit(uintptr_t window) {
    return MessageBoxW((HWND)window, L"退出工作台会丢弃未应用的本地编辑。后台 L2 和计算继续运行。\n确认退出前端？",
                       L"ReSpecTh · 退出前端", MB_ICONQUESTION | MB_OKCANCEL | MB_DEFBUTTON2) == IDOK;
}

void gate_appearance(int *theme, int *mica, unsigned char *rgb) {
    HIGHCONTRASTW high = {sizeof(high)};
    BOOL contrast_known = SystemParametersInfoW(SPI_GETHIGHCONTRAST, sizeof high, &high, 0);
    int contrast = contrast_known && (high.dwFlags & HCF_HIGHCONTRASTON);
    const wchar_t *personalize = L"Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize";
    DWORD light = 1, allowed = 0, length = sizeof(DWORD);
    RegGetValueW(HKEY_CURRENT_USER, personalize, L"AppsUseLightTheme", RRF_RT_REG_DWORD, NULL, &light, &length);
    length = sizeof(DWORD);
    RegGetValueW(HKEY_CURRENT_USER, personalize, L"EnableTransparency", RRF_RT_REG_DWORD, NULL, &allowed, &length);
    typedef LONG (WINAPI *VersionFunction)(OSVERSIONINFOW *);
    VersionFunction get_version = (VersionFunction)GetProcAddress(GetModuleHandleW(L"ntdll.dll"), "RtlGetVersion");
    OSVERSIONINFOW version = {sizeof(version)};
    int supported = get_version && get_version(&version) == 0 && version.dwBuildNumber >= 22621;
    *theme = contrast ? 2 : light ? 0 : 1;
    *mica = supported && contrast_known && !contrast && allowed && !GetSystemMetrics(SM_REMOTESESSION);
    COLORREF color = contrast ? GetSysColor(COLOR_WINDOW) : light ? RGB(243, 243, 243) : RGB(32, 32, 32);
    rgb[0] = GetRValue(color); rgb[1] = GetGValue(color); rgb[2] = GetBValue(color);
}
