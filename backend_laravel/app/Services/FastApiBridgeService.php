<?php

declare(strict_types=1);

namespace App\Services;

/**
 * Pure stateless HTTP passthrough to FastAPI (:8001) (API-09, AUT-01).
 * Zero business logic, zero database access, zero token/session storage.
 */
final class FastApiBridgeService
{
    private string $upstreamUrl;

    public function __construct(?string $upstreamUrl = null)
    {
        $envUrl = getenv('FASTAPI_UPSTREAM_URL');
        $raw = $upstreamUrl ?? (($envUrl !== false && $envUrl !== '') ? $envUrl : 'http://127.0.0.1:8001');
        $this->upstreamUrl = rtrim($raw, '/');
    }

    /**
     * @param array<string, string> $incomingHeaders
     * @return array{status: int, headers: array<string, string>, body: string}
     */
    public function forward(
        string $method,
        string $requestUri,
        array $incomingHeaders,
        string $rawBody
    ): array {
        $targetUrl = $this->upstreamUrl . $requestUri;

        $reqId = $incomingHeaders['x-request-id'] ?? $this->newUuidV4();
        $forwardHeaders = [
            'X-Request-ID: ' . $reqId,
            'X-Forwarded-By: rip-laravel-gateway',
        ];

        $passthroughKeys = ['authorization', 'content-type', 'accept', 'idempotency-key'];
        foreach ($passthroughKeys as $key) {
            if (isset($incomingHeaders[$key]) && $incomingHeaders[$key] !== '') {
                $forwardHeaders[] = ucwords($key, '-') . ': ' . $incomingHeaders[$key];
            }
        }

        $ch = curl_init($targetUrl);
        if ($ch === false) {
            return [
                'status' => 502,
                'headers' => ['Content-Type' => 'application/json', 'X-Request-ID' => $reqId],
                'body' => json_encode([
                    'code' => 'GATEWAY_INIT_FAILED',
                    'message' => 'تعذر تهيئة بوابة التمرير المؤقتة. | Gateway init failed.',
                    'request_id' => $reqId,
                ], JSON_UNESCAPED_UNICODE) ?: '{}',
            ];
        }

        $respHeaders = [];
        curl_setopt_array($ch, [
            CURLOPT_CUSTOMREQUEST => strtoupper($method),
            CURLOPT_RETURNTRANSFER => true,
            CURLOPT_HTTPHEADER => $forwardHeaders,
            CURLOPT_TIMEOUT => 30,
            CURLOPT_CONNECTTIMEOUT => 5,
            CURLOPT_HEADERFUNCTION => static function ($curl, string $headerLine) use (&$respHeaders): int {
                $len = strlen($headerLine);
                $parts = explode(':', $headerLine, 2);
                if (count($parts) === 2) {
                    $name = trim($parts[0]);
                    $val = trim($parts[1]);
                    $respHeaders[strtolower($name)] = $val;
                }
                return $len;
            },
        ]);

        if ($rawBody !== '' && in_array(strtoupper($method), ['POST', 'PUT', 'PATCH', 'DELETE'], true)) {
            curl_setopt($ch, CURLOPT_POSTFIELDS, $rawBody);
        }

        $body = curl_exec($ch);
        $status = (int) curl_getinfo($ch, CURLINFO_HTTP_CODE);
        $err = curl_error($ch);
        curl_close($ch);

        if ($body === false || $status === 0) {
            return [
                'status' => 502,
                'headers' => ['Content-Type' => 'application/json', 'X-Request-ID' => $reqId],
                'body' => json_encode([
                    'code' => 'UPSTREAM_UNAVAILABLE',
                    'message' => 'تعذر الوصول إلى خدمة التحليل الخلفية. | Upstream FastAPI unavailable.',
                    'request_id' => $reqId,
                    'details' => ['error' => $err],
                ], JSON_UNESCAPED_UNICODE) ?: '{}',
            ];
        }

        $outHeaders = [
            'Content-Type' => $respHeaders['content-type'] ?? 'application/json',
            'X-Request-ID' => $respHeaders['x-request-id'] ?? $reqId,
        ];

        return [
            'status' => $status,
            'headers' => $outHeaders,
            'body' => (string) $body,
        ];
    }

    private function newUuidV4(): string
    {
        $bytes = random_bytes(16);
        $bytes[6] = chr((ord($bytes[6]) & 0x0f) | 0x40);
        $bytes[8] = chr((ord($bytes[8]) & 0x3f) | 0x80);
        return vsprintf('%s%s-%s-%s-%s-%s%s%s', str_split(bin2hex($bytes), 4));
    }
}
