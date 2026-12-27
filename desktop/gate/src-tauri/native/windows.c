#define SECURITY_WIN32
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <windows.h>
#include <security.h>
#include <schannel.h>
#include <wincrypt.h>
#include <aclapi.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#pragma comment(lib, "secur32.lib")
#pragma comment(lib, "crypt32.lib")
#pragma comment(lib, "ws2_32.lib")
#pragma comment(lib, "advapi32.lib")

enum { BUFFER_SIZE = 65536 };
typedef struct {
    SOCKET socket;
    CredHandle credentials;
    CtxtHandle context;
    SecPkgContext_StreamSizes sizes;
    size_t encrypted_len, plain_pos, plain_len;
    unsigned char encrypted[BUFFER_SIZE], plain[BUFFER_SIZE];
} GateTls;

static int send_all(SOCKET socket, const void *buffer, size_t size) {
    const char *rest = buffer;
    while (size) {
        int n = send(socket, rest, (int)size, 0);
        if (n <= 0) return 0;
        rest += n;
        size -= n;
    }
    return 1;
}

static int receive_cipher(GateTls *tls) {
    if (tls->encrypted_len >= BUFFER_SIZE) return -1;
    int n = recv(tls->socket, (char *)tls->encrypted + tls->encrypted_len,
                 (int)(BUFFER_SIZE - tls->encrypted_len), 0);
    if (n > 0) tls->encrypted_len += n;
    return n;
}

static void keep_extra(GateTls *tls, SecBuffer *buffers, size_t count) {
    size_t extra = 0;
    for (size_t i = 0; i < count; ++i)
        if (buffers[i].BufferType == SECBUFFER_EXTRA) extra = buffers[i].cbBuffer;
    if (extra <= tls->encrypted_len)
        memmove(tls->encrypted, tls->encrypted + tls->encrypted_len - extra, extra);
    tls->encrypted_len = extra <= tls->encrypted_len ? extra : 0;
}

static int certificate_matches(GateTls *tls, const unsigned char *pin) {
    PCCERT_CONTEXT context = NULL;
    const BYTE address[] = {127, 0, 0, 1};
    if (QueryContextAttributesW(&tls->context, SECPKG_ATTR_REMOTE_CERT_CONTEXT, &context) != SEC_E_OK)
        return 0;
    BYTE digest[32];
    DWORD size = sizeof digest;
    int valid = 0;
    if (CertVerifyTimeValidity(NULL, context->pCertInfo) != 0 ||
        !CryptHashCertificate2(L"SHA256", 0, NULL, context->pbCertEncoded, context->cbCertEncoded, digest, &size) ||
        size != sizeof digest || memcmp(digest, pin, sizeof digest) != 0)
        goto finish;
    PCERT_EXTENSION extension = CertFindExtension(szOID_SUBJECT_ALT_NAME2,
        context->pCertInfo->cExtension, context->pCertInfo->rgExtension);
    if (!extension) goto finish;
    CERT_ALT_NAME_INFO *names = NULL;
    size = 0;
    if (!CryptDecodeObjectEx(X509_ASN_ENCODING, X509_ALTERNATE_NAME, extension->Value.pbData,
                             extension->Value.cbData, CRYPT_DECODE_ALLOC_FLAG, NULL, &names, &size))
        goto finish;
    for (DWORD i = 0; i < names->cAltEntry; ++i) {
        const CERT_ALT_NAME_ENTRY *name = &names->rgAltEntry[i];
        if (name->dwAltNameChoice == CERT_ALT_NAME_IP_ADDRESS && name->IPAddress.cbData == sizeof address &&
            memcmp(name->IPAddress.pbData, address, sizeof address) == 0) valid = 1;
    }
    LocalFree(names);
finish:
    CertFreeCertificateContext(context);
    return valid;
}

void gate_tls_free(GateTls *tls) {
    if (!tls) return;
    if (SecIsValidHandle(&tls->context)) DeleteSecurityContext(&tls->context);
    if (SecIsValidHandle(&tls->credentials)) FreeCredentialsHandle(&tls->credentials);
    SecureZeroMemory(tls, sizeof *tls);
    free(tls);
}

GateTls *gate_tls_open(uintptr_t socket, const unsigned char *pin, long *failure) {
    GateTls *tls = calloc(1, sizeof *tls);
    if (!tls) { *failure = SEC_E_INSUFFICIENT_MEMORY; return NULL; }
    tls->socket = (SOCKET)socket;
    SecInvalidateHandle(&tls->credentials);
    SecInvalidateHandle(&tls->context);
    SCHANNEL_CRED options = {0};
    options.dwVersion = SCHANNEL_CRED_VERSION;
    options.grbitEnabledProtocols = SP_PROT_TLS1_2_CLIENT;
    options.dwFlags = SCH_CRED_MANUAL_CRED_VALIDATION | SCH_CRED_NO_DEFAULT_CREDS;
    SECURITY_STATUS result = AcquireCredentialsHandleW(NULL, UNISP_NAME_W, SECPKG_CRED_OUTBOUND,
        NULL, &options, NULL, NULL, &tls->credentials, NULL);
    if (result != SEC_E_OK) goto fail;
    ULONG flags = ISC_REQ_STREAM | ISC_REQ_CONFIDENTIALITY | ISC_REQ_ALLOCATE_MEMORY |
                  ISC_REQ_MANUAL_CRED_VALIDATION | ISC_REQ_SEQUENCE_DETECT | ISC_REQ_REPLAY_DETECT;
    ULONG attrs = 0;
    int first = 1;
    for (unsigned step = 0; step < 32; ++step) {
        if (!first && !tls->encrypted_len && receive_cipher(tls) <= 0) goto fail;
        SecBuffer input[] = {
            {(unsigned long)tls->encrypted_len, SECBUFFER_TOKEN, tls->encrypted},
            {0, SECBUFFER_EMPTY, NULL}
        };
        SecBufferDesc in = {SECBUFFER_VERSION, 2, input};
        SecBuffer output = {0, SECBUFFER_TOKEN, NULL};
        SecBufferDesc out = {SECBUFFER_VERSION, 1, &output};
        result = InitializeSecurityContextW(&tls->credentials, first ? NULL : &tls->context, L"127.0.0.1",
            flags, 0, SECURITY_NATIVE_DREP, first ? NULL : &in, 0, &tls->context, &out, &attrs, NULL);
        first = 0;
        int written = !output.cbBuffer || send_all(tls->socket, output.pvBuffer, output.cbBuffer);
        if (output.pvBuffer) FreeContextBuffer(output.pvBuffer);
        if (!written) goto fail;
        if (result == SEC_E_INCOMPLETE_MESSAGE) {
            if (receive_cipher(tls) <= 0) goto fail;
            continue;
        }
        if (result != SEC_E_OK && result != SEC_I_CONTINUE_NEEDED) goto fail;
        keep_extra(tls, input, 2);
        if (result == SEC_E_OK) {
            if (!(attrs & ISC_RET_CONFIDENTIALITY) || !certificate_matches(tls, pin)) {
                result = SEC_E_WRONG_PRINCIPAL;
                goto fail;
            }
            result = QueryContextAttributesW(&tls->context, SECPKG_ATTR_STREAM_SIZES, &tls->sizes);
            if (result != SEC_E_OK) goto fail;
            if (!tls->sizes.cbMaximumMessage || (uint64_t)tls->sizes.cbHeader +
                tls->sizes.cbTrailer + tls->sizes.cbMaximumMessage > BUFFER_SIZE) goto fail;
            return tls;
        }
    }
fail:
    *failure = result;
    gate_tls_free(tls);
    return NULL;
}

int gate_tls_write(GateTls *tls, const unsigned char *bytes, size_t size) {
    unsigned char packet[BUFFER_SIZE];
    if (size > tls->sizes.cbMaximumMessage) size = tls->sizes.cbMaximumMessage;
    memcpy(packet + tls->sizes.cbHeader, bytes, size);
    SecBuffer buffers[] = {
        {tls->sizes.cbHeader, SECBUFFER_STREAM_HEADER, packet},
        {(ULONG)size, SECBUFFER_DATA, packet + tls->sizes.cbHeader},
        {tls->sizes.cbTrailer, SECBUFFER_STREAM_TRAILER, packet + tls->sizes.cbHeader + size},
        {0, SECBUFFER_EMPTY, NULL}
    };
    SecBufferDesc desc = {SECBUFFER_VERSION, 4, buffers};
    SECURITY_STATUS status = EncryptMessage(&tls->context, 0, &desc, 0);
    int ok = status == SEC_E_OK;
    for (unsigned i = 0; ok && i < 3; ++i)
        ok = send_all(tls->socket, buffers[i].pvBuffer, buffers[i].cbBuffer);
    SecureZeroMemory(packet, sizeof packet);
    return ok ? (int)size : -1;
}

int gate_tls_has_pending(const GateTls *tls) {
    return tls->plain_pos < tls->plain_len || tls->encrypted_len != 0;
}

int gate_tls_read(GateTls *tls, unsigned char *bytes, size_t capacity) {
    while (tls->plain_pos == tls->plain_len) {
        if (!tls->encrypted_len) {
            int n = receive_cipher(tls);
            if (n <= 0) return -1;
        }
        SecBuffer buffers[] = {
            {(ULONG)tls->encrypted_len, SECBUFFER_DATA, tls->encrypted},
            {0, SECBUFFER_EMPTY, NULL}, {0, SECBUFFER_EMPTY, NULL}, {0, SECBUFFER_EMPTY, NULL}
        };
        SecBufferDesc desc = {SECBUFFER_VERSION, 4, buffers};
        SECURITY_STATUS status = DecryptMessage(&tls->context, &desc, 0, NULL);
        if (status == SEC_I_CONTEXT_EXPIRED) return 0;
        if (status == SEC_E_INCOMPLETE_MESSAGE) {
            if (receive_cipher(tls) <= 0) return -1;
            continue;
        }
        if (status != SEC_E_OK) return -1;
        tls->plain_pos = tls->plain_len = 0;
        for (unsigned i = 0; i < 4; ++i) {
            if (buffers[i].BufferType != SECBUFFER_DATA) continue;
            if (buffers[i].cbBuffer > BUFFER_SIZE) return -1;
            tls->plain_len = buffers[i].cbBuffer;
            memcpy(tls->plain, buffers[i].pvBuffer, tls->plain_len);
            break;
        }
        keep_extra(tls, buffers, 4);
    }
    size_t size = tls->plain_len - tls->plain_pos;
    if (size > capacity) size = capacity;
    memcpy(bytes, tls->plain + tls->plain_pos, size);
    tls->plain_pos += size;
    return (int)size;
}

static HANDLE private_handle(const wchar_t *path, int directory) {
    HANDLE file = CreateFileW(path, READ_CONTROL | FILE_READ_ATTRIBUTES | (directory ? 0 : GENERIC_READ),
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    if (file == INVALID_HANDLE_VALUE) return file;
    BY_HANDLE_FILE_INFORMATION info;
    HANDLE token = NULL;
    PSID owner = NULL;
    PACL acl = NULL;
    PSECURITY_DESCRIPTOR descriptor = NULL;
    DWORD size = 0;
    TOKEN_USER *user = NULL;
    void *raw_ace = NULL;
    int ok = 0;
    if (!GetFileInformationByHandle(file, &info) ||
        (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) ||
        (!!(info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != !!directory) ||
        (!directory && info.nNumberOfLinks != 1)) goto finish;
    if (GetSecurityInfo(file, SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
                        &owner, NULL, &acl, NULL, &descriptor) != ERROR_SUCCESS ||
        !owner || !acl || acl->AceCount != 1 || !OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token))
        goto finish;
    GetTokenInformation(token, TokenUser, NULL, 0, &size);
    user = malloc(size);
    if (!user || !GetTokenInformation(token, TokenUser, user, size, &size) ||
        !EqualSid(owner, user->User.Sid) || !GetAce(acl, 0, &raw_ace)) goto finish;
    ACCESS_ALLOWED_ACE *ace = raw_ace;
    ok = ace->Header.AceType == ACCESS_ALLOWED_ACE_TYPE &&
         !(ace->Header.AceFlags & INHERIT_ONLY_ACE) &&
         EqualSid((PSID)&ace->SidStart, user->User.Sid);
finish:
    if (token) CloseHandle(token);
    if (descriptor) LocalFree(descriptor);
    free(user);
    if (!ok) { CloseHandle(file); return INVALID_HANDLE_VALUE; }
    return file;
}

int gate_private_directory(const wchar_t *path, uint64_t *volume, unsigned char *id) {
    HANDLE file = private_handle(path, 1);
    if (file == INVALID_HANDLE_VALUE) return 0;
    FILE_ID_INFO info;
    BOOL ok = GetFileInformationByHandleEx(file, FileIdInfo, &info, sizeof info);
    CloseHandle(file);
    if (ok) {
        *volume = info.VolumeSerialNumber;
        memcpy(id, info.FileId.Identifier, sizeof info.FileId.Identifier);
    }
    return ok != FALSE;
}

int gate_private_read(const wchar_t *path, unsigned char *buffer, unsigned capacity) {
    HANDLE file = private_handle(path, 0);
    if (file == INVALID_HANDLE_VALUE) return -1;
    LARGE_INTEGER size;
    DWORD got = 0;
    int ok = GetFileSizeEx(file, &size) && size.QuadPart > 0 && size.QuadPart < capacity &&
             ReadFile(file, buffer, (DWORD)size.QuadPart, &got, NULL) && got == size.QuadPart;
    CloseHandle(file);
    return ok ? (int)got : -1;
}

int gate_live_process(unsigned pid, double started) {
    HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (!process) return 0;
    FILETIME creation, exit, kernel, user;
    DWORD exit_code = 0;
    int ok = GetExitCodeProcess(process, &exit_code) && exit_code == STILL_ACTIVE &&
             GetProcessTimes(process, &creation, &exit, &kernel, &user);
    CloseHandle(process);
    if (!ok) return 0;
    ULARGE_INTEGER ticks;
    ticks.LowPart = creation.dwLowDateTime;
    ticks.HighPart = creation.dwHighDateTime;
    double value = (double)(ticks.QuadPart - 116444736000000000ULL) / 10000000.0;
    return value > started - .02 && value < started + .02;
}
#include "ui.inc"
