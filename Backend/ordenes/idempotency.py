"""Claves idempotentes para la creación de órdenes."""

import hashlib
import json

from .models import Orden


class IdempotencyConflict(Exception):
    """La misma clave de idempotencia se usó con datos distintos."""


def preparar_idempotencia(request):
    key = request.headers.get('Idempotency-Key', '').strip()
    if not key:
        raise ValueError('Debes enviar el encabezado Idempotency-Key.')
    if len(key) > 128 or any(ord(char) < 33 for char in key):
        raise ValueError('Idempotency-Key debe tener entre 1 y 128 caracteres válidos.')
    serialized = json.dumps(
        request.data,
        sort_keys=True,
        separators=(',', ':'),
        ensure_ascii=True,
        default=str,
    )
    request_hash = hashlib.sha256(serialized.encode('utf-8')).hexdigest()
    existing = Orden.objects.filter(
        usuario=request.user,
        idempotency_key=key,
    ).first()
    if existing and existing.request_hash != request_hash:
        raise IdempotencyConflict
    return key, request_hash, existing


def obtener_orden_idempotente(request, key, request_hash):
    existing = Orden.objects.filter(
        usuario=request.user,
        idempotency_key=key,
    ).first()
    if existing and existing.request_hash != request_hash:
        raise IdempotencyConflict
    return existing
