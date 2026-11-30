
"""API complementaria para productos almacenados en MongoDB."""

import logging
from decimal import Decimal

from bson import Decimal128, ObjectId
from django.utils import timezone
from pymongo import ReturnDocument
from pymongo.errors import PyMongoError

from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny, IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from .mongo import prod_collection
from .mongo_api_serializers import MongoProductoSerializer


logger = logging.getLogger(__name__)


def _imagenes_con_alt(nombre, imagenes):
    """
    Genera metadatos de compatibilidad para imágenes
    de productos almacenados antes de SCRUM-60.

    Para productos nuevos, los textos alternativos
    deben ser proporcionados por el administrador.
    """

    return [
        {
            "url": url,
            "alt": f"{nombre}, imagen {indice}",
        }
        for indice, url in enumerate(imagenes, start=1)
    ]


def _document_for_api(document):
    """
    Prepara un documento de MongoDB para responder
    mediante la API REST.
    """

    result = document.copy()

    result.setdefault("categoria", "Sin categoría")
    result.setdefault("stock_reservado", 0)

    # Compatibilidad con productos creados anteriormente.
    # Su versión lógica inicial es 1.
    result.setdefault("version", 1)

    # Los productos antiguos pueden no tener textos
    # alternativos. Se mantiene una representación
    # compatible para consultarlos.
    result.setdefault(
        "imagenes_alt",
        _imagenes_con_alt(
            result.get("nombre", "Producto"),
            result.get("imagenes", []),
        ),
    )

    result["stock_disponible"] = max(
        0,
        result["stock_fisico"] - result["stock_reservado"],
    )

    price = result["precio"]

    if isinstance(price, Decimal128):
        price = price.to_decimal()

    if isinstance(price, Decimal):
        if price != price.to_integral_value():
            raise ValidationError({
                "precio": (
                    "El precio guardado en MongoDB "
                    "debe ser un entero."
                )
            })

        price = int(price)

    result["precio"] = price

    return result


def _document_for_mongo(data):
    """
    Prepara los datos validados para almacenarlos
    en MongoDB.
    """

    result = data.copy()

    if "precio" in result:
        result["precio"] = int(result["precio"])

    if "moneda" in result:
        result["moneda"] = result["moneda"].upper()

    return result


def _mongo_unavailable():
    """
    Respuesta cuando MongoDB no se encuentra disponible.
    """

    logger.exception(
        "No se pudo completar la operación "
        "de productos en MongoDB."
    )

    return Response(
        {
            "detail": (
                "El servicio de productos "
                "no está disponible temporalmente."
            )
        },
        status=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


class MongoProductosAPIView(APIView):
    """
    Permite listar y crear productos.

    GET:
        Disponible para visitantes y clientes.

    POST:
        Exclusivo para administradores.
    """

    def get_permissions(self):
        if self.request.method in (
            "POST",
            "PUT",
            "PATCH",
            "DELETE",
        ):
            return [IsAdminUser()]

        return [AllowAny()]

    def get(self, request):
        # Los clientes solamente ven productos activos.
        query = (
            {}
            if request.user.is_staff
            else {"estado": "Activo"}
        )

        try:
            products = [
                MongoProductoSerializer(
                    _document_for_api(document)
                ).data
                for document in prod_collection.find(query).sort(
                    [
                        ("nombre", 1),
                        ("_id", 1),
                    ]
                )
            ]

        except PyMongoError:
            return _mongo_unavailable()

        return Response(products)

    def post(self, request):
        """
        Crea un producto con los datos validados.
        """

        serializer = MongoProductoSerializer(
            data=request.data
        )

        # Verifica todos los campos y las imágenes
        # antes de efectuar la inserción en MongoDB.
        serializer.is_valid(raise_exception=True)

        now = timezone.now()

        document = _document_for_mongo(
            serializer.validated_data
        )

        # El stock reservado comienza en cero.
        document["stock_reservado"] = 0

        # Los textos alternativos fueron validados
        # junto con las imágenes por el serializador.
        document["imagenes_alt"] = list(
            serializer.validated_data["imagenes_alt"]
        )

        # Primera versión del producto.
        document["version"] = 1

        # Fechas de creación y última actualización.
        document.update(
            created_at=now,
            updated_at=now,
        )

        try:
            result = prod_collection.insert_one(document)

        except PyMongoError:
            return _mongo_unavailable()

        document["_id"] = result.inserted_id

        return Response(
            MongoProductoSerializer(
                _document_for_api(document)
            ).data,
            status=status.HTTP_201_CREATED,
        )


class MongoProductoDetailAPIView(APIView):
    """
    Permite consultar, editar y eliminar
    un producto específico.
    """

    def get_permissions(self):
        if self.request.method in (
            "PUT",
            "PATCH",
            "DELETE",
        ):
            return [IsAdminUser()]

        return [AllowAny()]

    @staticmethod
    def _object_id(value):
        """
        Valida el identificador de MongoDB.
        """

        if not ObjectId.is_valid(value):
            return None

        return ObjectId(value)

    def get(self, request, pk):
        """
        Consulta un producto mediante su ID.
        """

        object_id = self._object_id(pk)

        if object_id is None:
            return Response(
                status=status.HTTP_404_NOT_FOUND
            )

        query = {"_id": object_id}

        if not request.user.is_staff:
            query["estado"] = "Activo"

        try:
            document = prod_collection.find_one(query)

        except PyMongoError:
            return _mongo_unavailable()

        if document is None:
            return Response(
                status=status.HTTP_404_NOT_FOUND
            )

        return Response(
            MongoProductoSerializer(
                _document_for_api(document)
            ).data
        )

    def _update(self, request, pk, *, partial):
        """
        Actualiza un producto de forma controlada.

        Protege los campos internos, impide modificar
        el stock físico y evita conflictos de versión.
        """

        object_id = self._object_id(pk)

        if object_id is None:
            return Response(
                status=status.HTTP_404_NOT_FOUND
            )

        # Campos internos que no pueden editarse.
        #
        # imagenes_alt sí puede editarse porque contiene
        # los textos alternativos del administrador.
        protected = {
            "id",
            "_id",
            "stock_reservado",
            "stock_disponible",
            "created_at",
            "updated_at",
        }

        forbidden = protected.intersection(request.data)

        if forbidden:
            return Response(
                {
                    "detail": (
                        "No puedes modificar campos internos: "
                        + ", ".join(sorted(forbidden))
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            existing = prod_collection.find_one(
                {"_id": object_id}
            )

            if existing is None:
                return Response(
                    status=status.HTTP_404_NOT_FOUND
                )

            # Comprobación opcional de la versión enviada.
            requested_version = request.data.get("version")
            current_version = existing.get("version", 1)

            if requested_version is not None:
                try:
                    requested_version = int(
                        requested_version
                    )

                except (TypeError, ValueError):
                    return Response(
                        {
                            "version": (
                                "Debe ser un entero."
                            )
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                if requested_version != current_version:
                    return Response(
                        {
                            "version": (
                                "El producto fue modificado "
                                "por otra operación. "
                                "Recarga antes de editar."
                            )
                        },
                        status=status.HTTP_409_CONFLICT,
                    )

            # Validación de los nuevos datos.
            #
            # Se utiliza el documento original para
            # comprobar si realmente cambian las imágenes.
            serializer = MongoProductoSerializer(
                _document_for_api(existing),
                data=request.data,
                partial=partial,
            )

            serializer.is_valid(
                raise_exception=True
            )

            # RF-17: El stock físico no puede modificarse
            # desde la edición normal de productos.
            # Los ajustes de existencias corresponden a RF-19.
            if "stock_fisico" in serializer.validated_data:
                stock_solicitado = (
                    serializer.validated_data["stock_fisico"]
                )

                stock_actual = existing["stock_fisico"]

                if stock_solicitado != stock_actual:
                    return Response(
                        {
                            "stock_fisico": (
                                "El stock físico no puede "
                                "modificarse desde la edición "
                                "de productos. Debe utilizarse "
                                "RF-19: Ajustar existencias."
                            )
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

            updates = _document_for_mongo(
                serializer.validated_data
            )

            # RF-17: Nunca actualizar el stock físico
            # mediante PUT o PATCH de productos.
            #
            # React puede seguir enviando el valor actual,
            # pero el Backend no lo modifica.
            updates.pop("stock_fisico", None)

            # La versión se administra exclusivamente
            # desde MongoDB con una operación atómica.
            updates.pop("version", None)

            # Mantener los textos alternativos existentes
            # si la edición no incluye nuevos metadatos.
            #
            # Si se reemplazan las imágenes, el serializador
            # exige y valida nuevos textos alternativos.
            if "imagenes_alt" in updates:
                updates["imagenes_alt"] = list(
                    updates["imagenes_alt"]
                )

            # Registrar cuándo se modificó el producto.
            updates["updated_at"] = timezone.now()

            # Filtro de actualización segura.
            filtro = {"_id": object_id}

            # El stock físico no se modifica desde RF-17.
            # Las reservas y los ajustes de existencias
            # corresponden a su flujo de inventario.

            # Detectar modificaciones concurrentes.
            if "version" in existing:
                filtro["version"] = current_version

            else:
                filtro["version"] = {
                    "$exists": False
                }

            # Actualización atómica.
            #
            # Los productos nuevos ya tienen version
            # y aumentan normalmente de uno en uno.
            #
            # Los productos antiguos pueden no tenerla.
            # Como su versión lógica inicial es 1,
            # su primera actualización debe dejarla en 2.
            incremento_version = (
                1 if "version" in existing else 2
            )

            updated = prod_collection.find_one_and_update(
                filtro,
                {
                    "$set": updates,
                    "$inc": {
                        "version": incremento_version
                    },
                },
                return_document=ReturnDocument.AFTER,
            )

        except PyMongoError:
            return _mongo_unavailable()

        if updated is None:
            return Response(
                {
                    "detail": (
                        "No se pudo actualizar el producto. "
                        "La versión pudo cambiar por otra "
                        "operación. Recarga el producto."
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        return Response(
            MongoProductoSerializer(
                _document_for_api(updated)
            ).data
        )

    def put(self, request, pk):
        """
        Actualización completa de un producto.
        """

        return self._update(
            request,
            pk,
            partial=False,
        )

    def patch(self, request, pk):
        """
        Actualización parcial de un producto.
        """

        return self._update(
            request,
            pk,
            partial=True,
        )

    def delete(self, request, pk):
        """
        Elimina un producto solamente cuando
        no mantiene stock reservado.

        Se conserva el comportamiento original.
        """

        object_id = self._object_id(pk)

        if object_id is None:
            return Response(
                status=status.HTTP_404_NOT_FOUND
            )

        try:
            result = prod_collection.delete_one(
                {
                    "_id": object_id,
                    "$expr": {
                        "$eq": [
                            {
                                "$ifNull": [
                                    "$stock_reservado",
                                    0,
                                ]
                            },
                            0,
                        ]
                    },
                }
            )

        except PyMongoError:
            return _mongo_unavailable()

        if result.deleted_count == 0:
            try:
                existing = prod_collection.find_one(
                    {"_id": object_id}
                )

            except PyMongoError:
                return _mongo_unavailable()

            if existing is not None:
                return Response(
                    {
                        "detail": (
                            "No se puede eliminar un "
                            "producto con stock reservado."
                        )
                    },
                    status=status.HTTP_409_CONFLICT,
                )

            return Response(
                status=status.HTTP_404_NOT_FOUND
            )

        return Response(
            status=status.HTTP_204_NO_CONTENT
        )
