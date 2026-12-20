import 'package:flutter/foundation.dart';

import '../services/api_exception.dart';

/// Keep a separate request queue per resource. A refresh after a mutation
/// must finish after any older read that was still in flight.
class LoadState {
  bool loading = false;
  String? error;
  Future<void>? _pending;

  Future<void> run(VoidCallback notify, Future<void> Function() read) {
    final previous = _pending;
    final next = _load(previous, notify, read);
    _pending = next;
    return next;
  }

  Future<void> _load(
    Future<void>? previous,
    VoidCallback notify,
    Future<void> Function() read,
  ) async {
    if (previous != null) await previous;
    loading = true;
    error = null;
    notify();
    try {
      await read();
    } on ApiException catch (e) {
      error = e.message;
    } on FormatException {
      error = 'Data tidak dapat dibaca. Coba lagi.';
    } finally {
      loading = false;
      notify();
    }
  }
}

class SessionNotifier extends ChangeNotifier {
  bool _disposed = false;

  @override
  void notifyListeners() {
    if (!_disposed) super.notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    super.dispose();
  }
}
