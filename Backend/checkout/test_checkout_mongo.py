
import os

from datetime import timedelta
from unittest import skipUnless
from uuid import uuid4

from bson import ObjectId

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from rest_framework.test import APIClient

from carrito.inventory import expirar_reservas_vencidas
from carrito.models import ReservaStock

from ordenes.models import (
    Orden,
    DetalleOrdenMongo,
    PagoTransaccion,
)

from productos.mongo import (
    prod_collection,
    inventory_reservations_collection,
)


User = get_user_model()


@skipUnless(
    os.environ.get("RUN_MONGO_INTEGRATION_TESTS") == "1",
    "Pruebas de integración MongoDB deshabilitadas.",
)
class CheckoutMongoTests(TestCase):

    # ==============================================
    # CONFIGURACION INICIAL
    # ==============================================

    def setUp(self):

        # Evitar modificar la base de datos normal.
        self.assertEqual(
            prod_collection.database.name,
            "nexo3d_pruebas",
        )

        self.assertEqual(
            inventory_reservations_collection.database.name,
            "nexo3d_pruebas",
        )

        self.assertEqual(
            os.environ.get("MONGO_URI"),
            "mongodb://localhost:27017/?replicaSet=rs0",
        )

        self.productos_prueba = []
        self.reservas_prueba = []

        self.addCleanup(self.limpiar_datos)

        self.cliente_a = User.objects.create_user(
            username="comprador_mongo_a",
            password="ClaveSegura2026!",
        )

        self.cliente_b = User.objects.create_user(
            username="comprador_mongo_b",
            password="ClaveSegura2026!",
        )

        self.api_a = APIClient()
        self.api_b = APIClient()

        self.api_a.force_login(self.cliente_a)
        self.api_b.force_login(self.cliente_b)

        self.url_preview = reverse(
            "api-checkout-vista-previa"
        )

        self.url_confirmar = reverse(
            "api-checkout-confirmar"
        )

        self.entrega = {
            "tipo_entrega": "retiro",
            "nombre_receptor": "Cliente de prueba",
        }

    # ==============================================
    # CREAR PRODUCTOS DE PRUEBA
    # ==============================================

    def crear_producto(self, stock, precio=5000):

        producto_id = ObjectId()

        self.productos_prueba.append(producto_id)

        prod_collection.insert_one({
            "_id": producto_id,
            "nombre": "PRODUCTO CHECKOUT PRUEBA",
            "precio": precio,
            "moneda": "CLP",
            "estado": "Activo",
            "stock_fisico": stock,
            "stock_reservado": 0,
            "version": 1,
        })

        return producto_id

    # ==============================================
    # CREAR ITEM DEL CHECKOUT
    # ==============================================

    def crear_item(self, producto_id, cantidad):

        return {
            "tipo": "mongo",
            "producto_id": str(producto_id),
            "cantidad": cantidad,
        }

    # ==============================================
    # CREAR CLAVE DE IDEMPOTENCIA
    # ==============================================

    def crear_clave(self, usuario):

        clave = str(uuid4())

        reserva_id = f"{usuario.pk}:{clave}"

        self.reservas_prueba.append(reserva_id)

        return clave

    # ==============================================
    # CONFIRMAR CHECKOUT
    # ==============================================

    def confirmar(self, api, items, clave):

        return api.post(
            self.url_confirmar,
            {
                "items": items,
                "entrega": self.entrega,
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY=clave,
        )

    # ==============================================
    # VERIFICAR STOCK
    # ==============================================

    def verificar_stock(
        self,
        producto_id,
        fisico,
        reservado,
        disponible,
    ):

        producto = prod_collection.find_one({
            "_id": producto_id
        })

        self.assertIsNotNone(producto)

        self.assertEqual(
            producto["stock_fisico"],
            fisico,
        )

        self.assertEqual(
            producto["stock_reservado"],
            reservado,
        )

        stock_disponible = (
            producto["stock_fisico"]
            - producto["stock_reservado"]
        )

        self.assertEqual(
            stock_disponible,
            disponible,
        )

        self.assertGreaterEqual(
            stock_disponible,
            0,
        )

    # ==============================================
    # LIMPIAR DATOS DE PRUEBA
    # ==============================================

    def limpiar_datos(self):

        inventory_reservations_collection.delete_many({
            "_id": {
                "$in": self.reservas_prueba
            }
        })

        prod_collection.delete_many({
            "_id": {
                "$in": self.productos_prueba
            }
        })

    # ==============================================
    # CREAR INTENTO DE PAGO SIMULADO
    # ==============================================

    def crear_pago(self, orden, estado):

        return PagoTransaccion.objects.create(
            orden=orden,
            idempotency_key=str(uuid4()),
            buy_order=uuid4().hex[:26],
            session_id=str(uuid4()),
            monto=orden.total,
            moneda=orden.moneda,
            estado=estado,
        )

    # ==============================================
    # PRUEBA 1: VISTA PREVIA SIN RESERVAR
    # ==============================================

    def test_vista_previa_no_reserva_stock(self):

        producto_id = self.crear_producto(10)

        items = [
            self.crear_item(producto_id, 3)
        ]

        respuesta = self.api_a.post(
            self.url_preview,
            {"items": items},
            format="json",
        )

        self.assertEqual(
            respuesta.status_code,
            200,
            respuesta.data,
        )

        self.assertEqual(
            respuesta.data["subtotal_productos"],
            15000,
        )

        self.assertFalse(
            Orden.objects.exists()
        )

        self.assertFalse(
            DetalleOrdenMongo.objects.exists()
        )

        self.assertEqual(
            inventory_reservations_collection.count_documents({
                "lines.product_id": str(producto_id)
            }),
            0,
        )

        self.verificar_stock(
            producto_id, 10, 0, 10
        )

        print("\nVista previa: SIN RESERVAR STOCK")

    # ==============================================
    # PRUEBA 2: CONFIRMACION RESERVA EXISTENCIAS
    # ==============================================

    def test_checkout_reserva_sin_descontar_fisico(self):

        producto_id = self.crear_producto(10)

        clave = self.crear_clave(self.cliente_a)

        respuesta = self.confirmar(
            self.api_a,
            [self.crear_item(producto_id, 3)],
            clave,
        )

        self.assertEqual(
            respuesta.status_code,
            201,
            respuesta.data,
        )

        orden = Orden.objects.get(
            pk=respuesta.data["id"]
        )

        self.assertEqual(
            orden.usuario_id,
            self.cliente_a.pk,
        )

        self.assertEqual(
            orden.estado,
            Orden.Estado.PENDIENTE,
        )

        self.assertEqual(orden.total, 15000)

        detalle = DetalleOrdenMongo.objects.get(
            orden=orden
        )

        self.assertEqual(
            detalle.producto_mongo_id,
            str(producto_id),
        )

        self.assertEqual(detalle.cantidad, 3)

        reserva = inventory_reservations_collection.find_one({
            "_id": f"{self.cliente_a.pk}:{clave}"
        })

        self.assertIsNotNone(reserva)

        self.assertEqual(
            reserva["order_id"],
            orden.pk,
        )

        self.assertEqual(
            reserva["user_id"],
            self.cliente_a.pk,
        )

        self.assertEqual(
            reserva["status"],
            "active",
        )

        self.assertEqual(
            reserva["lines"],
            [
                {
                    "product_id": str(producto_id),
                    "quantity": 3,
                }
            ],
        )

        self.assertGreater(
            reserva["expires_at"],
            reserva["created_at"],
        )

        self.verificar_stock(
            producto_id, 10, 3, 7
        )

        print("\nCheckout: RESERVA CORRECTA")
        print("Stock físico: 10")
        print("Stock reservado: 3")
        print("Stock disponible: 7")

    # ==============================================
    # PRUEBA 3: DOS CLIENTES Y LA ULTIMA UNIDAD
    # ==============================================

    def test_dos_clientes_ultima_unidad(self):

        producto_id = self.crear_producto(1)

        items = [
            self.crear_item(producto_id, 1)
        ]

        clave_a = self.crear_clave(self.cliente_a)
        clave_b = self.crear_clave(self.cliente_b)

        preview_a = self.api_a.post(
            self.url_preview,
            {"items": items},
            format="json",
        )

        preview_b = self.api_b.post(
            self.url_preview,
            {"items": items},
            format="json",
        )

        self.assertEqual(preview_a.status_code, 200)
        self.assertEqual(preview_b.status_code, 200)

        respuesta_a = self.confirmar(
            self.api_a, items, clave_a
        )

        respuesta_b = self.confirmar(
            self.api_b, items, clave_b
        )

        self.assertEqual(
            respuesta_a.status_code,
            201,
            respuesta_a.data,
        )

        self.assertEqual(
            respuesta_b.status_code,
            400,
            respuesta_b.data,
        )

        self.assertEqual(
            Orden.objects.count(),
            1,
        )

        self.assertEqual(
            inventory_reservations_collection.count_documents({
                "_id": {
                    "$in": self.reservas_prueba
                },
                "status": "active",
            }),
            1,
        )

        self.verificar_stock(
            producto_id, 1, 1, 0
        )

        print("\nCliente A: RESERVA ACEPTADA")
        print("Cliente B: RESERVA RECHAZADA")
        print("Casos de sobreventa: 0")

    # ==============================================
    # PRUEBA 4: IDEMPOTENCIA DEL CHECKOUT
    # ==============================================

    def test_checkout_repetido_no_duplica_reserva(self):

        producto_id = self.crear_producto(10)

        items = [
            self.crear_item(producto_id, 4)
        ]

        clave = self.crear_clave(self.cliente_a)

        primera = self.confirmar(
            self.api_a, items, clave
        )

        self.assertEqual(
            primera.status_code,
            201,
            primera.data,
        )

        for intento in range(1, 6):

            repetida = self.confirmar(
                self.api_a, items, clave
            )

            self.assertEqual(
                repetida.status_code,
                200,
                repetida.data,
            )

            self.assertEqual(
                repetida.data["id"],
                primera.data["id"],
            )

            self.verificar_stock(
                producto_id, 10, 4, 6
            )

            print(
                f"\nSolicitud repetida {intento}: CORRECTA"
            )

        self.assertEqual(
            Orden.objects.count(),
            1,
        )

        self.assertEqual(
            DetalleOrdenMongo.objects.count(),
            1,
        )

        self.assertEqual(
            inventory_reservations_collection.count_documents({
                "_id": f"{self.cliente_a.pk}:{clave}"
            }),
            1,
        )

        print("\nSolicitudes repetidas: 5/5")
        print("Órdenes duplicadas: 0")
        print("Reservas duplicadas: 0")

    # ==============================================
    # PRUEBA 5: STOCK INSUFICIENTE
    # ==============================================

    def test_stock_insuficiente_no_crea_reserva_parcial(self):

        producto_a = self.crear_producto(10)
        producto_b = self.crear_producto(2)

        clave = self.crear_clave(self.cliente_a)

        items = [
            self.crear_item(producto_a, 3),
            self.crear_item(producto_b, 5),
        ]

        respuesta = self.confirmar(
            self.api_a, items, clave
        )

        self.assertEqual(
            respuesta.status_code,
            400,
            respuesta.data,
        )

        self.assertFalse(
            Orden.objects.exists()
        )

        self.assertFalse(
            DetalleOrdenMongo.objects.exists()
        )

        self.assertFalse(
            ReservaStock.objects.exists()
        )

        self.assertIsNone(
            inventory_reservations_collection.find_one({
                "_id": f"{self.cliente_a.pk}:{clave}"
            })
        )

        self.verificar_stock(
            producto_a, 10, 0, 10
        )

        self.verificar_stock(
            producto_b, 2, 0, 2
        )

        print("\nCompra con stock insuficiente: RECHAZADA")
        print("Órdenes parciales: 0")
        print("Reservas parciales: 0")

    # ==============================================
    # PRUEBA 6: MISMA CLAVE CON DATOS DIFERENTES
    # ==============================================

    def test_misma_clave_con_datos_diferentes(self):

        producto_id = self.crear_producto(10)

        clave = self.crear_clave(self.cliente_a)

        primera = self.confirmar(
            self.api_a,
            [self.crear_item(producto_id, 3)],
            clave,
        )

        self.assertEqual(
            primera.status_code,
            201,
            primera.data,
        )

        segunda = self.confirmar(
            self.api_a,
            [self.crear_item(producto_id, 5)],
            clave,
        )

        self.assertEqual(
            segunda.status_code,
            409,
            segunda.data,
        )

        self.assertEqual(
            Orden.objects.count(),
            1,
        )

        self.verificar_stock(
            producto_id, 10, 3, 7
        )

        print("\nClave repetida con datos diferentes: RECHAZADA")

    # ==============================================
    # PRUEBA 7: CANCELACION SIN INTENTO DE PAGO
    # RF-30
    # ==============================================

    def test_cancelacion_sin_intento_de_pago(self):

        producto_id = self.crear_producto(10)

        clave = self.crear_clave(self.cliente_a)

        respuesta = self.confirmar(
            self.api_a,
            [self.crear_item(producto_id, 4)],
            clave,
        )

        self.assertEqual(
            respuesta.status_code,
            201,
            respuesta.data,
        )

        orden = Orden.objects.get(
            pk=respuesta.data["id"]
        )

        self.assertFalse(
            PagoTransaccion.objects.filter(
                orden=orden
            ).exists()
        )

        self.verificar_stock(
            producto_id, 10, 4, 6
        )

        url_cancelar = reverse(
            "api-ordenes-cancelar",
            args=[orden.pk],
        )

        cancelacion = self.api_a.post(url_cancelar)

        self.assertEqual(
            cancelacion.status_code,
            200,
            cancelacion.data,
        )

        orden.refresh_from_db()

        self.assertEqual(
            orden.estado,
            Orden.Estado.CANCELADO,
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": f"{self.cliente_a.pk}:{clave}"
        })

        self.assertEqual(
            reserva["status"],
            "released",
        )

        self.verificar_stock(
            producto_id, 10, 0, 10
        )

        print("\nRF-30: CANCELACION CORRECTA")
        print("Stock físico: 10")
        print("Stock reservado: 0")
        print("Stock disponible: 10")

    # ==============================================
    # PRUEBA 8: VENCIMIENTO SIN VERIFICAR PAGO
    # ==============================================

    def test_vencimiento_sin_verificar_pago(self):

        producto_id = self.crear_producto(10)

        clave = self.crear_clave(self.cliente_a)

        respuesta = self.confirmar(
            self.api_a,
            [self.crear_item(producto_id, 4)],
            clave,
        )

        self.assertEqual(
            respuesta.status_code,
            201,
            respuesta.data,
        )

        orden = Orden.objects.get(
            pk=respuesta.data["id"]
        )

        reserva_id = f"{self.cliente_a.pk}:{clave}"

        inventory_reservations_collection.update_one(
            {"_id": reserva_id},
            {
                "$set": {
                    "expires_at": (
                        timezone.now()
                        - timedelta(minutes=1)
                    )
                }
            },
        )

        expirar_reservas_vencidas(
            include_mongo=True
        )

        orden.refresh_from_db()

        self.assertEqual(
            orden.estado,
            Orden.Estado.PENDIENTE,
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": reserva_id
        })

        self.assertEqual(
            reserva["status"],
            "active",
        )

        self.verificar_stock(
            producto_id, 10, 4, 6
        )

        print("\nVencimiento sin verificar pago: BLOQUEADO")
        print("Stock reservado: PROTEGIDO")

    # ==============================================
    # PRUEBA 9: CANCELACIONES REPETIDAS
    # RF-30 - IDEMPOTENCIA
    # ==============================================

    def test_cancelacion_repetida_no_duplica_liberacion(self):

        producto_id = self.crear_producto(10)

        clave = self.crear_clave(self.cliente_a)

        respuesta = self.confirmar(
            self.api_a,
            [self.crear_item(producto_id, 4)],
            clave,
        )

        self.assertEqual(
            respuesta.status_code,
            201,
            respuesta.data,
        )

        orden = Orden.objects.get(
            pk=respuesta.data["id"]
        )

        url_cancelar = reverse(
            "api-ordenes-cancelar",
            args=[orden.pk],
        )

        primera = self.api_a.post(url_cancelar)

        self.assertEqual(
            primera.status_code,
            200,
            primera.data,
        )

        self.verificar_stock(
            producto_id, 10, 0, 10
        )

        for intento in range(1, 6):

            repetida = self.api_a.post(url_cancelar)

            self.assertEqual(
                repetida.status_code,
                400,
                repetida.data,
            )

            self.verificar_stock(
                producto_id, 10, 0, 10
            )

            print(
                f"\nCancelación repetida {intento}: STOCK PROTEGIDO"
            )

        orden.refresh_from_db()

        self.assertEqual(
            orden.estado,
            Orden.Estado.CANCELADO,
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": f"{self.cliente_a.pk}:{clave}"
        })

        self.assertEqual(
            reserva["status"],
            "released",
        )

        print("\nCancelaciones repetidas: 5/5")
        print("Liberaciones adicionales: 0")

    # ==============================================
    # PRUEBA 10: LIBERACION DE VARIOS PRODUCTOS
    # RF-30
    # ==============================================

    def test_cancelacion_libera_todos_los_productos(self):

        producto_a = self.crear_producto(10)
        producto_b = self.crear_producto(8)

        clave = self.crear_clave(self.cliente_a)

        respuesta = self.confirmar(
            self.api_a,
            [
                self.crear_item(producto_a, 3),
                self.crear_item(producto_b, 5),
            ],
            clave,
        )

        self.assertEqual(
            respuesta.status_code,
            201,
            respuesta.data,
        )

        orden = Orden.objects.get(
            pk=respuesta.data["id"]
        )

        self.verificar_stock(
            producto_a, 10, 3, 7
        )

        self.verificar_stock(
            producto_b, 8, 5, 3
        )

        url_cancelar = reverse(
            "api-ordenes-cancelar",
            args=[orden.pk],
        )

        cancelacion = self.api_a.post(url_cancelar)

        self.assertEqual(
            cancelacion.status_code,
            200,
            cancelacion.data,
        )

        orden.refresh_from_db()

        self.assertEqual(
            orden.estado,
            Orden.Estado.CANCELADO,
        )

        self.verificar_stock(
            producto_a, 10, 0, 10
        )

        self.verificar_stock(
            producto_b, 8, 0, 8
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": f"{self.cliente_a.pk}:{clave}"
        })

        self.assertEqual(
            reserva["status"],
            "released",
        )

        self.assertEqual(
            len(reserva["lines"]),
            2,
        )

        self.assertEqual(
            DetalleOrdenMongo.objects.filter(
                orden=orden
            ).count(),
            2,
        )

        print("\nRF-30: TODOS LOS PRODUCTOS LIBERADOS")
        print("Productos liberados: 2/2")
        print("Stock físico: SIN MODIFICACIONES")

    # ==============================================
    # PRUEBA 11: OTRO CLIENTE COMPRA STOCK LIBERADO
    # RF-30
    # ==============================================

    def test_otro_cliente_puede_comprar_stock_liberado(self):

        producto_id = self.crear_producto(1)

        items = [
            self.crear_item(producto_id, 1)
        ]

        clave_a = self.crear_clave(self.cliente_a)
        clave_b = self.crear_clave(self.cliente_b)

        respuesta_a = self.confirmar(
            self.api_a, items, clave_a
        )

        self.assertEqual(
            respuesta_a.status_code,
            201,
            respuesta_a.data,
        )

        self.verificar_stock(
            producto_id, 1, 1, 0
        )

        respuesta_b = self.confirmar(
            self.api_b, items, clave_b
        )

        self.assertEqual(
            respuesta_b.status_code,
            400,
            respuesta_b.data,
        )

        orden_a = Orden.objects.get(
            pk=respuesta_a.data["id"]
        )

        url_cancelar = reverse(
            "api-ordenes-cancelar",
            args=[orden_a.pk],
        )

        cancelacion = self.api_a.post(url_cancelar)

        self.assertEqual(
            cancelacion.status_code,
            200,
            cancelacion.data,
        )

        self.verificar_stock(
            producto_id, 1, 0, 1
        )

        nueva_clave_b = self.crear_clave(
            self.cliente_b
        )

        nueva_compra = self.confirmar(
            self.api_b,
            items,
            nueva_clave_b,
        )

        self.assertEqual(
            nueva_compra.status_code,
            201,
            nueva_compra.data,
        )

        self.verificar_stock(
            producto_id, 1, 1, 0
        )

        reserva_a = inventory_reservations_collection.find_one({
            "_id": f"{self.cliente_a.pk}:{clave_a}"
        })

        reserva_b = inventory_reservations_collection.find_one({
            "_id": f"{self.cliente_b.pk}:{nueva_clave_b}"
        })

        self.assertEqual(
            reserva_a["status"],
            "released",
        )

        self.assertEqual(
            reserva_b["status"],
            "active",
        )

        print("\nCliente A: CANCELACION CORRECTA")
        print("Cliente B: NUEVA RESERVA ACEPTADA")
        print("Stock liberado: DISPONIBLE PARA OTRA COMPRA")

    # ==============================================
    # PRUEBA 12: CANCELACION POR ADMINISTRADOR
    # RF-30
    # ==============================================

    def test_administrador_libera_reserva_sin_pago(self):

        administrador = User.objects.create_superuser(
            username="admin_reservas_mongo",
            email="admin_reservas@example.com",
            password="ClaveSegura2026!",
        )

        api_admin = APIClient()
        api_admin.force_login(administrador)

        producto_id = self.crear_producto(10)

        clave = self.crear_clave(self.cliente_a)

        respuesta = self.confirmar(
            self.api_a,
            [self.crear_item(producto_id, 6)],
            clave,
        )

        self.assertEqual(
            respuesta.status_code,
            201,
            respuesta.data,
        )

        orden = Orden.objects.get(
            pk=respuesta.data["id"]
        )

        self.verificar_stock(
            producto_id, 10, 6, 4
        )

        url_estado = reverse(
            "api-ordenes-estado",
            args=[orden.pk],
        )

        cancelacion = api_admin.patch(
            url_estado,
            {"estado": Orden.Estado.CANCELADO},
            format="json",
        )

        self.assertEqual(
            cancelacion.status_code,
            200,
            cancelacion.data,
        )

        orden.refresh_from_db()

        self.assertEqual(
            orden.estado,
            Orden.Estado.CANCELADO,
        )

        self.verificar_stock(
            producto_id, 10, 0, 10
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": f"{self.cliente_a.pk}:{clave}"
        })

        self.assertEqual(
            reserva["status"],
            "released",
        )

        print("\nRF-30: CANCELACION POR ADMINISTRADOR CORRECTA")

    # ==============================================
    # PRUEBA 13: PAGOS QUE IMPIDEN LIBERAR RESERVAS
    # RF-30
    # ==============================================

    def test_no_liberar_reservas_con_pagos_no_descartados(self):

        estados = [
            PagoTransaccion.Estado.CREANDO,
            PagoTransaccion.Estado.INICIADO,
            PagoTransaccion.Estado.CONFIRMANDO,
            PagoTransaccion.Estado.INDETERMINADO,
            PagoTransaccion.Estado.APROBADO,
            PagoTransaccion.Estado.ERROR,
        ]

        for estado in estados:

            with self.subTest(estado=estado):

                producto_id = self.crear_producto(10)

                clave = self.crear_clave(
                    self.cliente_a
                )

                respuesta = self.confirmar(
                    self.api_a,
                    [self.crear_item(producto_id, 4)],
                    clave,
                )

                self.assertEqual(
                    respuesta.status_code,
                    201,
                    respuesta.data,
                )

                orden = Orden.objects.get(
                    pk=respuesta.data["id"]
                )

                self.crear_pago(orden, estado)

                url_cancelar = reverse(
                    "api-ordenes-cancelar",
                    args=[orden.pk],
                )

                cancelacion = self.api_a.post(
                    url_cancelar
                )

                self.assertEqual(
                    cancelacion.status_code,
                    409,
                    cancelacion.data,
                )

                orden.refresh_from_db()

                self.assertEqual(
                    orden.estado,
                    Orden.Estado.PENDIENTE,
                )

                reserva = inventory_reservations_collection.find_one({
                    "_id": f"{self.cliente_a.pk}:{clave}"
                })

                self.assertEqual(
                    reserva["status"],
                    "active",
                )

                self.verificar_stock(
                    producto_id, 10, 4, 6
                )

                print(
                    f"\nPago {estado}: LIBERACION BLOQUEADA"
                )

    # ==============================================
    # PRUEBA 14: CANCELACION DE ORDEN AJENA
    # RF-30 - SEGURIDAD
    # ==============================================

    def test_cliente_no_puede_liberar_reserva_ajena(self):

        producto_id = self.crear_producto(10)

        clave = self.crear_clave(self.cliente_a)

        respuesta = self.confirmar(
            self.api_a,
            [self.crear_item(producto_id, 4)],
            clave,
        )

        self.assertEqual(
            respuesta.status_code,
            201,
            respuesta.data,
        )

        orden = Orden.objects.get(
            pk=respuesta.data["id"]
        )

        url_cancelar = reverse(
            "api-ordenes-cancelar",
            args=[orden.pk],
        )

        cancelacion = self.api_b.post(url_cancelar)

        self.assertEqual(
            cancelacion.status_code,
            404,
            cancelacion.data,
        )

        orden.refresh_from_db()

        self.assertEqual(
            orden.estado,
            Orden.Estado.PENDIENTE,
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": f"{self.cliente_a.pk}:{clave}"
        })

        self.assertEqual(
            reserva["status"],
            "active",
        )

        self.verificar_stock(
            producto_id, 10, 4, 6
        )

        print("\nCancelación de orden ajena: BLOQUEADA")

    # ==============================================
    # PRUEBA 15: LIBERACION INDIVISIBLE
    # RF-30 - ATOMICIDAD
    # ==============================================

    def test_error_no_produce_liberacion_parcial(self):

        productos = sorted(
            [
                self.crear_producto(10),
                self.crear_producto(8),
            ],
            key=str,
        )

        producto_a = productos[0]
        producto_b = productos[1]

        fisico_a = prod_collection.find_one({
            "_id": producto_a
        })["stock_fisico"]

        fisico_b = prod_collection.find_one({
            "_id": producto_b
        })["stock_fisico"]

        clave = self.crear_clave(self.cliente_a)

        respuesta = self.confirmar(
            self.api_a,
            [
                self.crear_item(producto_a, 3),
                self.crear_item(producto_b, 5),
            ],
            clave,
        )

        self.assertEqual(
            respuesta.status_code,
            201,
            respuesta.data,
        )

        orden = Orden.objects.get(
            pk=respuesta.data["id"]
        )

        # Simular una inconsistencia en el segundo producto.
        prod_collection.update_one(
            {"_id": producto_b},
            {"$set": {"stock_reservado": 2}},
        )

        url_cancelar = reverse(
            "api-ordenes-cancelar",
            args=[orden.pk],
        )

        cancelacion = self.api_a.post(url_cancelar)

        self.assertEqual(
            cancelacion.status_code,
            409,
            cancelacion.data,
        )

        orden.refresh_from_db()

        self.assertEqual(
            orden.estado,
            Orden.Estado.PENDIENTE,
        )

        # El primer producto debe conservar su reserva.
        self.verificar_stock(
            producto_a,
            fisico_a,
            3,
            fisico_a - 3,
        )

        # El segundo conserva el estado previo al intento.
        self.verificar_stock(
            producto_b,
            fisico_b,
            2,
            fisico_b - 2,
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": f"{self.cliente_a.pk}:{clave}"
        })

        self.assertEqual(
            reserva["status"],
            "active",
        )

        print("\nRF-30: LIBERACION CON ERROR RECHAZADA")
        print("Liberaciones parciales: 0")
        print("Reserva original: PROTEGIDA")


    # ==============================================
    # RF-30: PREPARAR RESERVA VENCIDA
    # ==============================================

    def preparar_reserva_vencida(self):

        producto_id = self.crear_producto(10)

        clave = self.crear_clave(self.cliente_a)

        respuesta = self.confirmar(
            self.api_a,
            [self.crear_item(producto_id, 4)],
            clave,
        )

        self.assertEqual(
            respuesta.status_code,
            201,
            respuesta.data,
        )

        orden = Orden.objects.get(
            usuario=self.cliente_a,
            idempotency_key=clave,
        )

        reserva_id = f"{self.cliente_a.pk}:{clave}"

        inventory_reservations_collection.update_one(
            {"_id": reserva_id},
            {
                "$set": {
                    "expires_at": (
                        timezone.now() - timedelta(minutes=1)
                    )
                }
            },
        )

        self.verificar_stock(
            producto_id, 10, 4, 6
        )

        return orden, producto_id, reserva_id

    # ==============================================
    # RF-30: PREPARAR INTENTO DE PAGO
    # ==============================================

    def preparar_pago_vencido(self, orden):

        from ordenes.models import PagoTransaccion

        return PagoTransaccion.objects.create(
            orden=orden,
            idempotency_key=str(uuid4()),
            buy_order=uuid4().hex[:26],
            session_id=str(uuid4()),
            monto=orden.total,
            moneda="CLP",
            estado=PagoTransaccion.Estado.INICIADO,
            token_ws=uuid4().hex + uuid4().hex,
        )

    # ==============================================
    # PRUEBA 16: VENCIMIENTO SIN PAGO
    # ==============================================

    def test_rf30_vencimiento_mongo_sin_pago(self):

        from django.core.management import call_command

        orden, producto_id, reserva_id = (
            self.preparar_reserva_vencida()
        )

        call_command("expirar_reservas")

        orden.refresh_from_db()

        reserva = inventory_reservations_collection.find_one(
            {"_id": reserva_id}
        )

        self.assertEqual(
            orden.estado,
            Orden.Estado.CANCELADO,
        )

        self.assertEqual(
            reserva["status"],
            "expired",
        )

        self.verificar_stock(
            producto_id, 10, 0, 10
        )

        print("\nRF-30: VENCIMIENTO MONGO CORRECTO")
        print("Stock fisico: 10")
        print("Stock reservado: 0")
        print("Stock disponible: 10")

    # ==============================================
    # PRUEBA 17: VENCIMIENTO REPETIDO
    # ==============================================

    def test_rf30_vencimiento_repetido(self):

        from django.core.management import call_command

        orden, producto_id, reserva_id = (
            self.preparar_reserva_vencida()
        )

        call_command("expirar_reservas")

        reserva_original = (
            inventory_reservations_collection.find_one(
                {"_id": reserva_id}
            )
        )

        for intento in range(5):

            call_command("expirar_reservas")

            self.verificar_stock(
                producto_id, 10, 0, 10
            )

            reserva_actual = (
                inventory_reservations_collection.find_one(
                    {"_id": reserva_id}
                )
            )

            self.assertEqual(
                reserva_actual,
                reserva_original,
            )

            print(
                f"\nVencimiento repetido {intento + 1}: CORRECTO"
            )

        orden.refresh_from_db()

        self.assertEqual(
            orden.estado,
            Orden.Estado.CANCELADO,
        )

        print("\nVencimientos repetidos: 5/5")
        print("Liberaciones adicionales: 0")

    # ==============================================
    # PRUEBA 18: PAGO RECHAZADO VERIFICADO
    # ==============================================

    def test_rf30_mongo_pago_rechazado(self):

        from django.core.management import call_command
        from unittest.mock import patch
        from ordenes.models import PagoTransaccion

        orden, producto_id, reserva_id = (
            self.preparar_reserva_vencida()
        )

        pago = self.preparar_pago_vencido(orden)

        respuesta_webpay = {
            "buy_order": pago.buy_order,
            "session_id": pago.session_id,
            "amount": pago.monto,
            "status": "FAILED",
            "response_code": 5,
        }

        with patch(
            "ordenes.pagos_api.consultar_transaccion_webpay",
            return_value=respuesta_webpay,
        ) as consultar:

            call_command("expirar_reservas")

            consultar.assert_called_once_with(
                pago.token_ws
            )

        orden.refresh_from_db()
        pago.refresh_from_db()

        reserva = inventory_reservations_collection.find_one(
            {"_id": reserva_id}
        )

        self.assertEqual(
            pago.estado,
            PagoTransaccion.Estado.RECHAZADO,
        )

        self.assertEqual(
            orden.estado,
            Orden.Estado.CANCELADO,
        )

        self.assertEqual(
            reserva["status"],
            "released",
        )

        self.verificar_stock(
            producto_id, 10, 0, 10
        )

        print("\nRF-30: RECHAZO MONGO VERIFICADO")
        print("Reserva liberada correctamente")
        print("Stock fisico: SIN MODIFICACIONES")

    # ==============================================
    # PRUEBA 19: PAGO APROBADO VERIFICADO
    # ==============================================

    def test_rf30_mongo_pago_aprobado(self):

        from django.core.management import call_command
        from unittest.mock import patch
        from ordenes.models import PagoTransaccion

        orden, producto_id, reserva_id = (
            self.preparar_reserva_vencida()
        )

        pago = self.preparar_pago_vencido(orden)

        respuesta_webpay = {
            "buy_order": pago.buy_order,
            "session_id": pago.session_id,
            "amount": pago.monto,
            "status": "AUTHORIZED",
            "response_code": 0,
        }

        with patch(
            "ordenes.pagos_api.consultar_transaccion_webpay",
            return_value=respuesta_webpay,
        ) as consultar:

            call_command("expirar_reservas")

            consultar.assert_called_once_with(
                pago.token_ws
            )

        orden.refresh_from_db()
        pago.refresh_from_db()

        reserva = inventory_reservations_collection.find_one(
            {"_id": reserva_id}
        )

        self.assertEqual(
            pago.estado,
            PagoTransaccion.Estado.APROBADO,
        )

        self.assertEqual(
            orden.estado,
            Orden.Estado.PROCESANDO,
        )

        self.assertEqual(
            reserva["status"],
            "confirmed",
        )

        self.verificar_stock(
            producto_id, 6, 0, 6
        )

        print("\nRF-30: PAGO APROBADO PROTEGIDO")
        print("Reserva consolidada, no liberada")
        print("Stock fisico: 6")
        print("Stock reservado: 0")

    # ==============================================
    # PRUEBA 20: PAGO INCIERTO
    # ==============================================

    def test_rf30_mongo_pago_incierto(self):

        from django.core.management import call_command
        from unittest.mock import patch
        from ordenes.models import PagoTransaccion

        orden, producto_id, reserva_id = (
            self.preparar_reserva_vencida()
        )

        pago = self.preparar_pago_vencido(orden)

        respuesta_webpay = {
            "buy_order": pago.buy_order,
            "session_id": pago.session_id,
            "amount": pago.monto,
            "status": "INITIALIZED",
            "response_code": 0,
        }

        with patch(
            "ordenes.pagos_api.consultar_transaccion_webpay",
            return_value=respuesta_webpay,
        ) as consultar:

            call_command("expirar_reservas")

            consultar.assert_called_once_with(
                pago.token_ws
            )

        orden.refresh_from_db()
        pago.refresh_from_db()

        reserva = inventory_reservations_collection.find_one(
            {"_id": reserva_id}
        )

        self.assertEqual(
            pago.estado,
            PagoTransaccion.Estado.INDETERMINADO,
        )

        self.assertEqual(
            orden.estado,
            Orden.Estado.PENDIENTE,
        )

        self.assertEqual(
            reserva["status"],
            "active",
        )

        self.verificar_stock(
            producto_id, 10, 4, 6
        )

        print("\nRF-30: PAGO INCIERTO")
        print("Liberacion bloqueada correctamente")
        print("Stock reservado: PROTEGIDO")

    # ==============================================
    # PRUEBA 21: ERROR DE COMUNICACION
    # ==============================================

    def test_rf30_mongo_error_webpay(self):

        from django.core.management import call_command
        from unittest.mock import patch
        from ordenes.models import PagoTransaccion
        from ordenes.webpay import WebpayGatewayError

        orden, producto_id, reserva_id = (
            self.preparar_reserva_vencida()
        )

        pago = self.preparar_pago_vencido(orden)

        with patch(
            "ordenes.pagos_api.consultar_transaccion_webpay",
            side_effect=WebpayGatewayError(
                "Error de conexion simulado"
            ),
        ) as consultar:

            call_command("expirar_reservas")

            consultar.assert_called_once_with(
                pago.token_ws
            )

        orden.refresh_from_db()
        pago.refresh_from_db()

        reserva = inventory_reservations_collection.find_one(
            {"_id": reserva_id}
        )

        self.assertEqual(
            pago.estado,
            PagoTransaccion.Estado.INDETERMINADO,
        )

        self.assertEqual(
            orden.estado,
            Orden.Estado.PENDIENTE,
        )

        self.assertEqual(
            reserva["status"],
            "active",
        )

        self.verificar_stock(
            producto_id, 10, 4, 6
        )

        print("\nRF-30: ERROR DE COMUNICACION")
        print("Reserva protegida hasta conciliacion")