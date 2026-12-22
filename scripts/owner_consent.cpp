// Desktop Windows Hello adapter. No credentials, assertions or approval decisions from the client.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <UserConsentVerifierInterop.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Security.Credentials.UI.h>
#include <cstdio>
#include <fcntl.h>
#include <io.h>
#include <iostream>
#include <iterator>
#include <string>

using namespace winrt;
using namespace Windows::Foundation;
using namespace Windows::Security::Credentials::UI;

LRESULT CALLBACK route(HWND window, UINT event, WPARAM wp, LPARAM lp) {
    if (event == WM_COMMAND && LOWORD(wp) == IDOK && HIWORD(wp) == BN_CLICKED) {
        SetWindowLongPtrW(window, GWLP_USERDATA, 1);
        return 0;
    }
    return DefWindowProcW(window, event, wp, lp);
}

int main(int argc, char** argv) try {
    init_apartment(apartment_type::multi_threaded);
    if (UserConsentVerifier::CheckAvailabilityAsync().get() != UserConsentVerifierAvailability::Available)
        return 1;
    // Some Windows installations expose the verifier without its HWND extension.
    // Select once, before any prompt. Never retry a denied or failed verification.
    com_ptr<IUserConsentVerifierInterop> verifier;
    try {
        verifier = get_activation_factory<UserConsentVerifier, IUserConsentVerifierInterop>();
    } catch (hresult_error const& error) {
        if (error.code() != E_NOINTERFACE) throw;
    }
    if (argc == 2 && std::string(argv[1]) == "--check") {
        std::cout << (verifier ? "available:window" : "available:system");
        return 0;
    }
    // The pipe carries UTF-8 with CRLF paragraphs for the Win32 edit control.
    if (_setmode(_fileno(stdin), _O_BINARY) == -1) return 2;
    std::string challenge, title;
    if (argc != 1 || !std::getline(std::cin, challenge) || !std::getline(std::cin, title)
        || challenge.size() != 64 || title.empty()) return 2;
    std::string detail{std::istreambuf_iterator<char>(std::cin), {}};
    if (detail.empty() || detail.size() > 2000000 || detail.find('\0') != std::string::npos) return 2;
    auto caption = to_hstring(title);
    auto text = to_hstring(detail);
    WNDCLASSW window{};
    window.lpfnWndProc = route;
    window.hInstance = GetModuleHandleW(nullptr);
    window.lpszClassName = L"CeoAgentConfirmation";
    window.hbrBackground = GetSysColorBrush(COLOR_WINDOW);
    if (!RegisterClassW(&window)) return 3;
    HWND parent = CreateWindowExW(WS_EX_TOPMOST, window.lpszClassName, caption.c_str(),
        WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_VISIBLE, CW_USEDEFAULT, CW_USEDEFAULT,
        760, 560, nullptr, nullptr, GetModuleHandleW(nullptr), nullptr);
    if (!parent) return 3;
    HWND summary = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", text.c_str(),
        WS_CHILD | WS_VISIBLE | ES_READONLY | ES_MULTILINE | WS_VSCROLL | ES_AUTOVSCROLL,
        12, 12, 715, 440, parent, nullptr, GetModuleHandleW(nullptr), nullptr);
    HWND confirm = CreateWindowW(L"BUTTON", L"核对以上范围后使用 Windows Hello 验证", WS_CHILD | WS_VISIBLE,
        150, 466, 440, 36, parent, reinterpret_cast<HMENU>(IDOK), GetModuleHandleW(nullptr), nullptr);
    if (!summary || !confirm || GetWindowTextLengthW(summary) != static_cast<int>(text.size())) return 3;
    SetForegroundWindow(parent);
    MSG msg{};
    // A message from another process cannot substitute for a verified WinRT result.
    bool requested = false;
    while (IsWindow(parent) && GetMessageW(&msg, nullptr, 0, 0) > 0) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
        if (GetWindowLongPtrW(parent, GWLP_USERDATA)) { requested = true; break; }
    }
    if (!requested || !IsWindow(parent)) return 4;
    EnableWindow(confirm, FALSE);
    IAsyncOperation<UserConsentVerificationResult> result{nullptr};
    if (verifier) {
        check_hresult(verifier->RequestVerificationForWindowAsync(parent,
            static_cast<HSTRING>(get_abi(caption)), guid_of<decltype(result)>(), put_abi(result)));
    } else {
        // The system dialog has no owner HWND. Do not cover it with the review window.
        if (!SetWindowPos(parent, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE)) return 3;
        result = UserConsentVerifier::RequestVerificationAsync(caption);
    }
    while (result.Status() == Windows::Foundation::AsyncStatus::Started) {
        MsgWaitForMultipleObjects(0, nullptr, FALSE, 80, QS_ALLINPUT);
        while (PeekMessageW(&msg, nullptr, 0, 0, PM_REMOVE)) {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        if (!IsWindow(parent)) return 4;
    }
    if (!IsWindow(parent)) return 4;
    if (result.Status() == Windows::Foundation::AsyncStatus::Error) check_hresult(result.ErrorCode());
    if (result.Status() == Windows::Foundation::AsyncStatus::Canceled) return 7;
    if (result.Status() != Windows::Foundation::AsyncStatus::Completed) return 6;
    auto outcome = result.GetResults();
    if (outcome == UserConsentVerificationResult::Canceled) return 7;
    if (outcome == UserConsentVerificationResult::DeviceBusy || outcome == UserConsentVerificationResult::DeviceNotPresent
        || outcome == UserConsentVerificationResult::DisabledByPolicy || outcome == UserConsentVerificationResult::NotConfiguredForUser)
        return 8;
    if (outcome != UserConsentVerificationResult::Verified) return 5;
    DestroyWindow(parent);
    std::cout << "verified:" << challenge;
    return 0;
} catch (hresult_error const& error) {
    return error.code().value < 0 ? error.code().value : 6;
} catch (...) {
    return 6;
}
