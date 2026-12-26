<?php

declare(strict_types=1);

use App\Http\Controllers\GatewayController;

/**
 * Temporary Laravel Gateway Route Table (API-09, AUT-01).
 * Note: /api/v1/integrations/* bypasses Laravel and hits FastAPI directly.
 *
 * @param array<string, string> $headers
 * @return array{status: int, headers: array<string, string>, body: string}
 */
function dispatchGatewayRoute(string $method, string $requestUri, array $headers, string $rawBody): array
{
    $path = parse_url($requestUri, PHP_URL_PATH) ?: '/';

    // /api/v1/integrations/* hits FastAPI directly (never via temporary Laravel gateway)
    if (str_starts_with($path, '/api/v1/integrations/')) {
        return [
            'status' => 404,
            'headers' => ['Content-Type' => 'application/json'],
            'body' => json_encode([
                'code' => 'DIRECT_FASTAPI_ONLY',
                'message' => 'نقاط التكامل تتصل بـ FastAPI مباشرة. | Integration endpoints must call FastAPI directly.',
            ], JSON_UNESCAPED_UNICODE) ?: '{}',
        ];
    }

    $allowedPrefixes = ['/healthz', '/readyz', '/api/v1/'];
    $matched = false;
    foreach ($allowedPrefixes as $prefix) {
        if ($path === $prefix || str_starts_with($path, $prefix)) {
            $matched = true;
            break;
        }
    }

    if (!$matched) {
        return [
            'status' => 404,
            'headers' => ['Content-Type' => 'application/json'],
            'body' => json_encode([
                'code' => 'NOT_FOUND',
                'message' => 'المسار غير موجود. | Route not found.',
            ], JSON_UNESCAPED_UNICODE) ?: '{}',
        ];
    }

    $controller = new GatewayController();
    return $controller->proxy($method, $requestUri, $headers, $rawBody);
}
