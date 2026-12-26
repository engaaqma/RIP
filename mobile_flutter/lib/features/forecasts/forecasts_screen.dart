import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/providers.dart';
import '../../core/state_views.dart';

final forecastDataProvider = FutureProvider.autoDispose<Map<String, dynamic>>(
  (ref) => ref.watch(apiClientProvider).getJson('/api/v1/ml/forecast'),
);

final clustersDataProvider = FutureProvider.autoDispose<Map<String, dynamic>>(
  (ref) => ref.watch(apiClientProvider).getJson('/api/v1/ml/clusters'),
);

class ForecastsScreen extends ConsumerWidget {
  const ForecastsScreen({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final fcAsync = ref.watch(forecastDataProvider);
    final clAsync = ref.watch(clustersDataProvider);

    return fcAsync.when(
      loading: () => const RipLoadingView(message: 'جاري قراءة التوقعات...'),
      error: (err, _) => RipErrorView(
        message: err.toString(),
        onRetry: () {
          ref.invalidate(forecastDataProvider);
          ref.invalidate(clustersDataProvider);
        },
      ),
      data: (fc) {
        final status = '${fc['status'] ?? 'insufficient_data'}';
        if (status != 'ok') {
          return RipEmptyView(
            icon: Icons.auto_graph_rounded,
            title: 'المتوقع لأسبوعك القادم غير متاح بعد',
            subtitle:
                '${fc['message_ar'] ?? 'نحتاج مزيداً من البيانات لتفعيل التوقعات.'}',
          );
        }

        final currency = '${fc['base_currency'] ?? 'YER'}';
        final preds = (fc['predictions'] as List<dynamic>?) ?? [];
        final confPct = ((num.tryParse('${fc['confidence_score']}') ?? 0) * 100)
            .round();
        final clusters = clAsync.valueOrNull;
        final clusterItems = (clusters?['items'] as List<dynamic>?) ?? [];

        return RefreshIndicator(
          onRefresh: () async {
            ref.invalidate(forecastDataProvider);
            ref.invalidate(clustersDataProvider);
          },
          child: ListView(
            padding: const EdgeInsets.all(14),
            children: [
              Card(
                child: Padding(
                  padding: const EdgeInsets.all(14),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        'المتوقع لأسبوعك القادم (ثقة $confPct%)',
                        style: Theme.of(context).textTheme.titleMedium,
                      ),
                      const SizedBox(height: 8),
                      for (final raw in preds) ...[
                        _ForecastDayRow(
                          day: raw as Map<String, dynamic>,
                          currency: currency,
                        ),
                        const Divider(height: 12),
                      ],
                    ],
                  ),
                ),
              ),
              if (clusterItems.isNotEmpty) ...[
                const SizedBox(height: 10),
                Card(
                  child: Padding(
                    padding: const EdgeInsets.all(14),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          'تصنيف الأصناف حسب الأداء',
                          style: Theme.of(context).textTheme.titleMedium,
                        ),
                        const SizedBox(height: 8),
                        for (final raw in clusterItems.take(8))
                          ListTile(
                            dense: true,
                            contentPadding: EdgeInsets.zero,
                            title: Text(
                              '${(raw as Map<String, dynamic>)['item_name']}',
                            ),
                            trailing: Chip(
                              label: Text(
                                _humanClusterLabel('${raw['cluster']}'),
                              ),
                            ),
                          ),
                      ],
                    ),
                  ),
                ),
              ],
            ],
          ),
        );
      },
    );
  }

  /// UX-01: Human restaurant owner language, never raw ML terminology.
  String _humanClusterLabel(String cluster) {
    return switch (cluster) {
      'star' => 'أصناف تربحك أكثر',
      'slow' => 'أصناف بطيئة',
      _ => 'أداء متوسط',
    };
  }
}

class _ForecastDayRow extends StatelessWidget {
  final Map<String, dynamic> day;
  final String currency;

  const _ForecastDayRow({required this.day, required this.currency});

  @override
  Widget build(BuildContext context) {
    final minV = num.tryParse('${day['min_sales']}') ?? 0;
    final maxV = num.tryParse('${day['max_sales']}') ?? 0;
    final isSlump = day['is_slump_day'] == true;
    return Row(
      children: [
        Expanded(child: Text('${day['forecast_date']}')),
        if (isSlump)
          const Padding(
            padding: EdgeInsets.symmetric(horizontal: 6),
            child: Icon(Icons.trending_down, size: 16),
          ),
        Text(
          '${formatLocalCurrency(minV, currency)} - ${formatLocalCurrency(maxV, currency)}',
          style: const TextStyle(fontWeight: FontWeight.w600),
        ),
      ],
    );
  }
}
