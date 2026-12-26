<?php

declare(strict_types=1);

require_once __DIR__ . '/../app/Services/FastApiBridgeService.php';
require_once __DIR__ . '/../app/Http/Controllers/GatewayController.php';
require_once __DIR__ . '/../routes/api.php';

$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
$requestUri = $_SERVER['REQUEST_URI'] ?? '/';
$rawBody = file_get_contents('php://input') ?: '';

$headers = [];
foreach ($_SERVER as $key => $value) {
    if (!is_string($value)) {
        continue;
    }
    if (str_starts_with($key, 'HTTP_')) {
        $name = strtolower(str_replace('_', '-', substr($key, 5)));
        $headers[$name] = $value;
    } elseif ($key === 'CONTENT_TYPE') {
        $headers['content-type'] = $value;
    }
}

$result = dispatchGatewayRoute($method, $requestUri, $headers, $rawBody);

http_response_code($result['status']);
foreach ($result['headers'] as $name => $val) {
    header($name . ': ' . $val);
}
echo $result['body'];
