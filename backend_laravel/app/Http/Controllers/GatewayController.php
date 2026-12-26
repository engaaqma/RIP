<?php

declare(strict_types=1);

namespace App\Http\Controllers;

use App\Services\FastApiBridgeService;

/**
 * Stateless Gateway Controller forwarding all permitted routes to FastAPI (:8001).
 */
final class GatewayController
{
    private FastApiBridgeService $bridge;

    public function __construct(?FastApiBridgeService $bridge = null)
    {
        $this->bridge = $bridge ?? new FastApiBridgeService();
    }

    /**
     * @param array<string, string> $headers
     * @return array{status: int, headers: array<string, string>, body: string}
     */
    public function proxy(string $method, string $requestUri, array $headers, string $body): array
    {
        return $this->bridge->forward($method, $requestUri, $headers, $body);
    }
}
