
"""Validación de los documentos de producto almacenados en MongoDB."""

import ipaddress
import socket
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)

from rest_framework import serializers


class _SinRedirecciones(HTTPRedirectHandler):
    """
    Impide seguir redirecciones hacia direcciones
    que no han sido validadas.
    """

    def redirect_request(
        self, req, fp, code, msg, headers, newurl
    ):
        return None


def _validar_destino_publico(url):
    """
    Solo permite destinos HTTP/HTTPS públicos.

    Evita aceptar direcciones locales o privadas
    como referencias de imágenes de productos.
    """

    parsed = urlsplit(url)

    if parsed.scheme.lower() not in ("http", "https"):
        raise serializers.ValidationError(
            "La URL de imagen debe usar HTTP o HTTPS."
        )

    if not parsed.hostname or parsed.username or parsed.password:
        raise serializers.ValidationError(
            "La dirección de imagen no es válida."
        )

    try:
        puerto = parsed.port
    except ValueError:
        raise serializers.ValidationError(
            "El puerto de la imagen no es válido."
        )

    # Solo se permiten los puertos web convencionales.
    if puerto not in (None, 80, 443):
        raise serializers.ValidationError(
            "La imagen debe utilizar un puerto web estándar."
        )

    try:
        direcciones = socket.getaddrinfo(
            parsed.hostname,
            puerto or (443 if parsed.scheme == "https" else 80),
            type=socket.SOCK_STREAM,
        )
    except (OSError, UnicodeError):
        raise serializers.ValidationError(
            "No se pudo resolver el servidor de la imagen."
        )

    if not direcciones:
        raise serializers.ValidationError(
            "No se encontró el servidor de la imagen."
        )

    for resultado in direcciones:
        direccion = resultado[4][0]

        try:
            ip = ipaddress.ip_address(direccion)
        except ValueError:
            raise serializers.ValidationError(
                "El servidor de la imagen no es válido."
            )

        if not ip.is_global:
            raise serializers.ValidationError(
                "No se permiten imágenes alojadas "
                "en redes privadas o locales."
            )


def _comprobar_imagen_remota(url):
    """
    Comprueba que la URL responda con contenido
    de imagen y no con una página HTML.

    Esta validación se realiza al crear un producto
    o cuando se cambia su conjunto de imágenes.
    """

    _validar_destino_publico(url)

    opener = build_opener(
        ProxyHandler({}),
        _SinRedirecciones(),
    )

    tipos_admitidos = {
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/gif",
        "image/avif",
        "image/bmp",
    }

    encabezados = {
        "User-Agent": "Nexo3D-ImageValidator/1.0",
        "Accept": "image/jpeg,image/png,image/webp,image/gif,image/avif,image/bmp",
    }

    # Algunos servidores no admiten HEAD. En esos casos
    # se intenta GET sin descargar el archivo completo.
    for metodo in ("HEAD", "GET"):
        solicitud = Request(
            url,
            headers=encabezados,
            method=metodo,
        )

        try:
            with opener.open(solicitud, timeout=6) as respuesta:
                tipo = (
                    respuesta.headers.get_content_type().lower()
                )

                if tipo not in tipos_admitidos:
                    raise serializers.ValidationError(
                        "La URL no entrega una imagen válida. "
                        f"Contenido recibido: {tipo}."
                    )

                if metodo == "GET":
                    # Leer una muestra mínima para confirmar
                    # que el servidor entrega contenido.
                    muestra = respuesta.read(32)

                    if not muestra:
                        raise serializers.ValidationError(
                            "La imagen está vacía."
                        )

                return

        except HTTPError as error:
            if error.code in (301, 302, 303, 307, 308):
                raise serializers.ValidationError(
                    "La URL de imagen redirige a otra dirección. "
                    "Utiliza una URL directa."
                )

            if metodo == "HEAD" and error.code in (405, 501):
                continue

            raise serializers.ValidationError(
                "No se pudo acceder a la imagen. "
                f"HTTP {error.code}."
            )

        except (URLError, TimeoutError, OSError):
            if metodo == "HEAD":
                continue

            raise serializers.ValidationError(
                "No se pudo comprobar la imagen remota."
            )

    raise serializers.ValidationError(
        "No se pudo validar el contenido de la imagen."
    )


class ImagenProductoURLField(serializers.URLField):
    """
    Valida el formato de una URL de imagen.

    La comprobación remota se realiza por separado,
    para no volver a consultar imágenes que no cambian.
    """

    def to_internal_value(self, data):
        url = super().to_internal_value(data)

        parsed = urlsplit(url)

        if parsed.scheme.lower() not in ("http", "https"):
            raise serializers.ValidationError(
                "La URL de imagen debe usar HTTP o HTTPS."
            )

        return url


class ImagenProductoAltSerializer(serializers.Serializer):
    """
    Metadatos de accesibilidad de cada imagen.

    El texto alternativo debe describir la imagen,
    no ser simplemente un número o una cadena vacía.
    """

    url = ImagenProductoURLField(max_length=2048)

    alt = serializers.CharField(
        max_length=250,
        allow_blank=False,
        trim_whitespace=True,
    )

    def validate_alt(self, value):
        texto = value.strip()

        if len(texto) < 10:
            raise serializers.ValidationError(
                "El texto alternativo debe contener "
                "al menos 10 caracteres descriptivos."
            )

        return texto


class MongoProductoSerializer(serializers.Serializer):
    # Identificador único generado por MongoDB.
    # No puede modificarse desde la API.
    id = serializers.CharField(
        source="_id",
        read_only=True,
    )

    # Información general del producto.
    nombre = serializers.CharField(max_length=100)
    categoria = serializers.CharField(max_length=100)
    descripcion = serializers.CharField(max_length=2000)
    marca = serializers.CharField(max_length=100)

    # Precio estrictamente positivo en pesos chilenos.
    precio = serializers.IntegerField(min_value=1)
    moneda = serializers.CharField(max_length=3)

    # Control de inventario.
    stock_fisico = serializers.IntegerField(min_value=0)
    stock_reservado = serializers.IntegerField(read_only=True)
    stock_disponible = serializers.IntegerField(read_only=True)

    # Estado del producto.
    estado = serializers.ChoiceField(
        choices=("Activo", "Inactivo"),
        default="Activo",
    )

    # Se conserva el formato de URL utilizado por React.
    # Deben existir entre cuatro y seis imágenes.
    imagenes = serializers.ListField(
        child=ImagenProductoURLField(max_length=2048),
        min_length=4,
        max_length=6,
    )

    # Metadatos de accesibilidad.
    # Cada URL necesita un texto alternativo descriptivo.
    imagenes_alt = ImagenProductoAltSerializer(
        many=True,
        required=False,
    )

    # Control interno de versiones.
    version = serializers.IntegerField(read_only=True)

    # Fechas administradas por el Backend.
    created_at = serializers.DateTimeField(read_only=True)
    updated_at = serializers.DateTimeField(read_only=True)

    def validate_moneda(self, value):
        """
        Solo permite la moneda CLP.
        """

        moneda = value.strip().upper()

        if moneda != "CLP":
            raise serializers.ValidationError(
                "Solo se admite la moneda CLP."
            )

        return moneda

    def validate(self, attrs):
        """
        Verifica la cantidad, accesibilidad y
        correspondencia de las imágenes.

        En una edición parcial, las imágenes existentes
        pueden conservarse sin enviarlas nuevamente.
        """

        attrs = super().validate(attrs)

        existente = self.instance or {}

        imagenes = attrs.get(
            "imagenes",
            existente.get("imagenes"),
        )

        metadatos = attrs.get(
            "imagenes_alt",
            existente.get("imagenes_alt"),
        )

        imagenes_cambiadas = (
            self.instance is None
            or (
                "imagenes" in attrs
                and imagenes != existente.get("imagenes")
            )
        )

        metadatos_cambiados = "imagenes_alt" in attrs

        # Para productos nuevos se exige texto alternativo.
        # También se exige al sustituir imágenes.
        if imagenes_cambiadas and not metadatos_cambiados:
            raise serializers.ValidationError({
                "imagenes_alt": (
                    "Debes proporcionar un texto alternativo "
                    "descriptivo para cada imagen."
                )
            })

        # Productos antiguos sin metadatos pueden seguir
        # editando otros campos, sin sustituir imágenes.
        if metadatos is None:
            return attrs

        if imagenes is None:
            raise serializers.ValidationError({
                "imagenes": (
                    "Debes proporcionar las imágenes "
                    "del producto."
                )
            })

        if len(metadatos) != len(imagenes):
            raise serializers.ValidationError({
                "imagenes_alt": (
                    "Cada imagen debe tener su propio "
                    "texto alternativo."
                )
            })

        for indice, (url, metadata) in enumerate(
            zip(imagenes, metadatos),
            start=1,
        ):
            if metadata["url"] != url:
                raise serializers.ValidationError({
                    "imagenes_alt": (
                        f"La URL de la imagen {indice} "
                        "no coincide con sus metadatos."
                    )
                })

        # Evita consultar repetidamente las mismas URL.
        # Solo revisa la red cuando se crean o sustituyen
        # imágenes.
        if imagenes_cambiadas:
            for indice, url in enumerate(imagenes, start=1):
                try:
                    _comprobar_imagen_remota(url)
                except serializers.ValidationError as error:
                    raise serializers.ValidationError({
                        "imagenes": {
                            indice - 1: error.detail
                        }
                    })

        return attrs
