import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/providers.dart';
import '../../core/state_views.dart';

final inventoryProvider = FutureProvider.autoDispose<Map<String, dynamic>>(
  (ref) => ref.watch(apiClientProvider).getJson('/api/v1/inventory'),
);

class InventoryScreen extends ConsumerWidget {
  const InventoryScreen({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final asyncInv = ref.watch(inventoryProvider);

    return asyncInv.when(
      loading: () =>
          const RipLoadingView(message: 'جاري تحميل حالة المخزون...'),
      error: (err, _) => RipErrorView(
        message: err.toString(),
        onRetry: () => ref.invalidate(inventoryProvider),
      ),
      data: (data) {
        final items = (data['items'] as List<dynamic>?) ?? [];
        if (items.isEmpty) {
          return const RipEmptyView(
            icon: Icons.inventory_2_outlined,
            title: 'لا توجد أصناف مخزون مسجلة',
            subtitle: 'أضف أصناف المخزون من لوحة الويب لمتابعة التنبيهات هنا.',
          );
        }

        return RefreshIndicator(
          onRefresh: () async => ref.invalidate(inventoryProvider),
          child: ListView.builder(
            padding: const EdgeInsets.all(14),
            itemCount: items.length,
            itemBuilder: (context, index) {
              final row = items[index] as Map<String, dynamic>;
              final name = '${row['item_name'] ?? ''}';
              final unit = '${row['unit'] ?? ''}';
              final qty = '${row['current_qty'] ?? 0}';
              final threshold = '${row['reorder_threshold'] ?? 0}';
              final alert = row['alert_active'] == true;

              return Card(
                child: ListTile(
                  leading: Icon(
                    alert
                        ? Icons.warning_amber_rounded
                        : Icons.check_circle_outline,
                    color: alert
                        ? Theme.of(context).colorScheme.error
                        : Theme.of(context).colorScheme.primary,
                  ),
                  title: Text(name),
                  subtitle: Text('الرصيد: $qty $unit | حد الطلب: $threshold'),
                  // UX-07: Icon + text label (never color alone)
                  trailing: Chip(label: Text(alert ? 'منخفض' : 'جيد')),
                ),
              );
            },
          ),
        );
      },
    );
  }
}
