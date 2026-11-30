
import os

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace
from unittest import skipUnless

from bson import ObjectId
from django.test import SimpleTestCase
from django.utils import timezone

from productos.mongo import (
    inventory_movements_collection,
    prod_collection,
    inventory_reservations_collection,
)

from .inventory import (
    _reservar_mongo,
    _liberar_mongo,
    confirmar_reserva_mongo,
    StockInsuficiente,
    ConflictoReserva,
)


# ==================================================
# VALIDACION DE RESERVAS
# ==================================================

class ValidacionReservaTests(SimpleTestCase):

    def test_vencimiento_requiere_verificar_pago(self):

        with self.assertRaisesMessage(
            ConflictoReserva,
            "Primero se debe verificar el estado del pago.",
        ):

            _liberar_mongo(
                "reserva_prueba",
                "expired",
            )



# ==================================================
# PRUEBAS REALES DEL INVENTARIO INTEGRADO
# ==================================================

@skipUnless(
    os.environ.get("RUN_MONGO_INTEGRATION_TESTS") == "1",
    "Pruebas de integración MongoDB deshabilitadas.",
)
class EvitarSobreventaTests(SimpleTestCase):

    def setUp(self):

        self.assertEqual(
            prod_collection.database.name,
            "nexo3d_pruebas",
            "Las pruebas deben ejecutarse en nexo3d_pruebas.",
        )

        self.assertEqual(
            inventory_reservations_collection.database.name,
            "nexo3d_pruebas",
        )

        self.assertEqual(
            os.environ.get("MONGO_URI"),
            "mongodb://localhost:27017/?replicaSet=rs0",
            "Las pruebas deben utilizar MongoDB local.",
        )

        self.productos_prueba = []
        self.reservas_prueba = []
        self.ordenes_prueba = []

        self.addCleanup(self.limpiar_datos)

    # ==================================================
    # FUNCIONES AUXILIARES
    # ==================================================

    def crear_producto(self, stock, estado="Activo"):

        producto_id = ObjectId()

        self.productos_prueba.append(producto_id)

        prod_collection.insert_one({
            "_id": producto_id,
            "nombre": "PRODUCTO DE PRUEBA",
            "estado": estado,
            "stock_fisico": stock,
            "stock_reservado": 0,
        })

        return producto_id

    def crear_orden(self, orden_id, usuario_id):

        self.ordenes_prueba.append(orden_id)

        return SimpleNamespace(
            pk=orden_id,
            usuario_id=usuario_id,
        )

    def crear_clave(self, orden):

        clave = str(ObjectId())

        reserva_id = f"{orden.usuario_id}:{clave}"

        self.reservas_prueba.append(reserva_id)

        return clave

    def reservar(self, orden, clave, productos):

        return _reservar_mongo(
            orden,
            clave,
            f"hash-{clave}",
            productos,
            timezone.now() + timedelta(minutes=15),
        )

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

    def limpiar_datos(self):

        if self.ordenes_prueba:

            inventory_movements_collection.delete_many({
                "order_id": {
                    "$in": self.ordenes_prueba
                }
            })

        if self.reservas_prueba:

            inventory_reservations_collection.delete_many({
                "_id": {
                    "$in": self.reservas_prueba
                }
            })

        if self.productos_prueba:

            prod_collection.delete_many({
                "_id": {
                    "$in": self.productos_prueba
                }
            })

    # ==================================================
    # RNF-08: 20 PRUEBAS DE CONCURRENCIA
    # ==================================================

    def test_ultima_unidad_concurrente(self):

        pruebas_exitosas = 0

        for intento in range(1, 21):

            producto_id = self.crear_producto(1)

            orden_a = self.crear_orden(
                intento * 2,
                1001,
            )

            orden_b = self.crear_orden(
                intento * 2 + 1,
                1002,
            )

            clave_a = self.crear_clave(orden_a)
            clave_b = self.crear_clave(orden_b)

            reserva_a = f"{orden_a.usuario_id}:{clave_a}"
            reserva_b = f"{orden_b.usuario_id}:{clave_b}"

            barrera = Barrier(2, timeout=10)

            def intentar_reserva(orden, clave):

                barrera.wait()

                try:

                    self.reservar(
                        orden,
                        clave,
                        [{
                            "product_id": str(producto_id),
                            "quantity": 1,
                        }],
                    )

                    return "exitosa"

                except StockInsuficiente:

                    return "rechazada"

            with ThreadPoolExecutor(max_workers=2) as executor:

                cliente_a = executor.submit(
                    intentar_reserva,
                    orden_a,
                    clave_a,
                )

                cliente_b = executor.submit(
                    intentar_reserva,
                    orden_b,
                    clave_b,
                )

                resultado_a = cliente_a.result()
                resultado_b = cliente_b.result()

            resultados = [
                resultado_a,
                resultado_b,
            ]

            self.assertEqual(
                resultados.count("exitosa"),
                1,
            )

            self.assertEqual(
                resultados.count("rechazada"),
                1,
            )

            self.verificar_stock(
                producto_id,
                fisico=1,
                reservado=1,
                disponible=0,
            )

            cantidad_reservas = (
                inventory_reservations_collection.count_documents({
                    "_id": {
                        "$in": [reserva_a, reserva_b]
                    },
                    "status": "active",
                })
            )

            self.assertEqual(
                cantidad_reservas,
                1,
            )

            pruebas_exitosas += 1

            print(
                f"\nPrueba {intento}/20 | "
                f"Cliente A: {resultado_a} | "
                f"Cliente B: {resultado_b} | "
                "Stock disponible: 0 | CORRECTO"
            )

        self.assertEqual(pruebas_exitosas, 20)

        print("\n======================================")
        print("RESULTADO FINAL - INVENTARIO INTEGRADO")
        print(f"Pruebas exitosas: {pruebas_exitosas}/20")
        print("Casos de sobreventa: 0")
        print("======================================")

    # ==================================================
    # RF-29: RESERVA INDIVISIBLE
    # ==================================================

    def test_reserva_indivisible(self):

        producto_a, producto_b = sorted([
            self.crear_producto(10),
            self.crear_producto(10),
        ])

        prod_collection.update_one(
            {"_id": producto_b},
            {"$set": {"stock_fisico": 2}},
        )

        orden = self.crear_orden(101, 1001)
        clave = self.crear_clave(orden)

        with self.assertRaises(StockInsuficiente):

            self.reservar(
                orden,
                clave,
                [
                    {
                        "product_id": str(producto_a),
                        "quantity": 3,
                    },
                    {
                        "product_id": str(producto_b),
                        "quantity": 5,
                    },
                ],
            )

        self.verificar_stock(
            producto_a,
            fisico=10,
            reservado=0,
            disponible=10,
        )

        self.verificar_stock(
            producto_b,
            fisico=2,
            reservado=0,
            disponible=2,
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": f"{orden.usuario_id}:{clave}"
        })

        self.assertIsNone(reserva)

        print("\nReserva indivisible: CORRECTO")

    # ==================================================
    # RF-29: IDEMPOTENCIA
    # ==================================================

    def test_reserva_repetida_no_duplica_stock(self):

        producto_id = self.crear_producto(10)

        orden = self.crear_orden(102, 1001)
        clave = self.crear_clave(orden)

        productos = [{
            "product_id": str(producto_id),
            "quantity": 7,
        }]

        primera_reserva = self.reservar(
            orden,
            clave,
            productos,
        )

        segunda_reserva = self.reservar(
            orden,
            clave,
            productos,
        )

        self.assertEqual(
            primera_reserva["_id"],
            segunda_reserva["_id"],
        )

        self.verificar_stock(
            producto_id,
            fisico=10,
            reservado=7,
            disponible=3,
        )

        print("\nReserva repetida sin duplicación: CORRECTO")

    def test_misma_clave_con_datos_diferentes(self):

        producto_id = self.crear_producto(10)

        orden = self.crear_orden(103, 1001)
        clave = self.crear_clave(orden)

        self.reservar(
            orden,
            clave,
            [{
                "product_id": str(producto_id),
                "quantity": 3,
            }],
        )

        with self.assertRaises(ConflictoReserva):

            self.reservar(
                orden,
                clave,
                [{
                    "product_id": str(producto_id),
                    "quantity": 5,
                }],
            )

        self.verificar_stock(
            producto_id,
            fisico=10,
            reservado=3,
            disponible=7,
        )

        print("\nClave repetida con datos distintos: CORRECTO")

    # ==================================================
    # RB-04: PRODUCTOS INACTIVOS
    # ==================================================

    def test_producto_inactivo_no_se_puede_reservar(self):

        producto_id = self.crear_producto(
            10,
            estado="Inactivo",
        )

        orden = self.crear_orden(104, 1001)
        clave = self.crear_clave(orden)

        with self.assertRaises(StockInsuficiente):

            self.reservar(
                orden,
                clave,
                [{
                    "product_id": str(producto_id),
                    "quantity": 1,
                }],
            )

        self.verificar_stock(
            producto_id,
            fisico=10,
            reservado=0,
            disponible=10,
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": f"{orden.usuario_id}:{clave}"
        })

        self.assertIsNone(reserva)

        print("\nProtección de producto inactivo: CORRECTO")

    # ==================================================
    # RF-30: LIBERACION DE EXISTENCIAS
    # ==================================================

    def test_liberar_reserva_sin_descontar_stock_fisico(self):

        producto_id = self.crear_producto(10)

        orden = self.crear_orden(105, 1001)
        clave = self.crear_clave(orden)

        self.reservar(
            orden,
            clave,
            [{
                "product_id": str(producto_id),
                "quantity": 7,
            }],
        )

        self.verificar_stock(
            producto_id,
            fisico=10,
            reservado=7,
            disponible=3,
        )

        reserva_id = f"{orden.usuario_id}:{clave}"

        resultado = _liberar_mongo(
            reserva_id,
            "released",
            pago_descartado=True,
        )

        self.assertEqual(resultado, orden.pk)

        self.verificar_stock(
            producto_id,
            fisico=10,
            reservado=0,
            disponible=10,
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": reserva_id
        })

        self.assertEqual(
            reserva["status"],
            "released",
        )

        resultado_repetido = _liberar_mongo(
            reserva_id,
            "released",
            pago_descartado=True,
        )

        self.assertIsNone(resultado_repetido)

        self.verificar_stock(
            producto_id,
            fisico=10,
            reservado=0,
            disponible=10,
        )

        print("\nLiberación idempotente de reserva: CORRECTO")

    # ==================================================
    # RF-33: CONSOLIDACION DE EXISTENCIAS
    # ==================================================

    def test_consolidacion_exitosa(self):

        producto_id = self.crear_producto(10)

        orden = self.crear_orden(201, 1001)
        clave = self.crear_clave(orden)

        orden.idempotency_key = clave

        self.reservar(
            orden,
            clave,
            [{
                "product_id": str(producto_id),
                "quantity": 7,
            }],
        )

        self.verificar_stock(
            producto_id,
            fisico=10,
            reservado=7,
            disponible=3,
        )

        resultado = confirmar_reserva_mongo(
            orden,
            pago_verificado=True,
        )

        self.assertEqual(
            resultado["status"],
            "confirmed",
        )

        movimiento_id = (
            f"{orden.pk}:mongo:venta:{producto_id}"
        )
        movimiento = inventory_movements_collection.find_one({
            "_id": movimiento_id
        })
        self.assertEqual(movimiento["order_id"], orden.pk)
        self.assertEqual(movimiento["producto_id"], str(producto_id))
        self.assertEqual(movimiento["cantidad"], 7)

        self.verificar_stock(
            producto_id,
            fisico=3,
            reservado=0,
            disponible=3,
        )

        print("\nConsolidación de inventario: CORRECTO")

    # ==================================================
    # RNF-09: CONFIRMACIONES REPETIDAS
    # ==================================================

    def test_cinco_confirmaciones_repetidas(self):

        producto_id = self.crear_producto(10)

        orden = self.crear_orden(202, 1001)
        clave = self.crear_clave(orden)

        orden.idempotency_key = clave

        self.reservar(
            orden,
            clave,
            [{
                "product_id": str(producto_id),
                "quantity": 7,
            }],
        )

        for intento in range(1, 6):

            resultado = confirmar_reserva_mongo(
                orden,
                pago_verificado=True,
            )

            self.assertEqual(
                resultado["status"],
                "confirmed",
            )

            self.assertEqual(
                inventory_movements_collection.count_documents({
                    "order_id": orden.pk,
                    "tipo": "venta",
                }),
                1,
            )

            self.verificar_stock(
                producto_id,
                fisico=3,
                reservado=0,
                disponible=3,
            )

            print(
                f"\nConfirmación {intento}/5 | "
                "Stock físico: 3 | "
                "Stock reservado: 0 | CORRECTO"
            )

        cantidad_reservas = (
            inventory_reservations_collection.count_documents({
                "_id": f"{orden.usuario_id}:{clave}",
                "status": "confirmed",
            })
        )

        self.assertEqual(cantidad_reservas, 1)

        print("\nConfirmaciones repetidas: 5/5")
        print("Descuentos adicionales: 0")

    # ==================================================
    # RF-33: CONSOLIDACION INDIVISIBLE
    # ==================================================

    def test_consolidacion_indivisible(self):

        producto_a, producto_b = sorted([
            self.crear_producto(10),
            self.crear_producto(10),
        ])

        orden = self.crear_orden(203, 1001)
        clave = self.crear_clave(orden)

        orden.idempotency_key = clave

        self.reservar(
            orden,
            clave,
            [
                {
                    "product_id": str(producto_a),
                    "quantity": 3,
                },
                {
                    "product_id": str(producto_b),
                    "quantity": 5,
                },
            ],
        )

        prod_collection.update_one(
            {"_id": producto_b},
            {"$set": {"stock_reservado": 2}},
        )

        with self.assertRaises(StockInsuficiente):

            confirmar_reserva_mongo(
                orden,
                pago_verificado=True,
            )

        self.verificar_stock(
            producto_a,
            fisico=10,
            reservado=3,
            disponible=7,
        )

        self.verificar_stock(
            producto_b,
            fisico=10,
            reservado=2,
            disponible=8,
        )

        self.assertEqual(
            inventory_movements_collection.count_documents({
                "order_id": orden.pk,
                "tipo": "venta",
            }),
            0,
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": f"{orden.usuario_id}:{clave}"
        })

        self.assertEqual(
            reserva["status"],
            "active",
        )

        print("\nConsolidación indivisible: CORRECTO")

    # ==================================================
    # PROTECCION CONTRA PAGOS NO VERIFICADOS
    # ==================================================

    def test_consolidacion_sin_pago_verificado(self):

        producto_id = self.crear_producto(10)

        orden = self.crear_orden(204, 1001)
        clave = self.crear_clave(orden)

        orden.idempotency_key = clave

        self.reservar(
            orden,
            clave,
            [{
                "product_id": str(producto_id),
                "quantity": 7,
            }],
        )

        with self.assertRaises(ConflictoReserva):

            confirmar_reserva_mongo(
                orden,
                pago_verificado=False,
            )

        self.verificar_stock(
            producto_id,
            fisico=10,
            reservado=7,
            disponible=3,
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": f"{orden.usuario_id}:{clave}"
        })

        self.assertEqual(
            reserva["status"],
            "active",
        )

        print("\nProtección de pago no verificado: CORRECTO")

    # ==================================================
    # IMPEDIR CONFIRMACION DE RESERVAS LIBERADAS
    # ==================================================

    def test_no_confirmar_reserva_liberada(self):

        producto_id = self.crear_producto(10)

        orden = self.crear_orden(205, 1001)
        clave = self.crear_clave(orden)

        orden.idempotency_key = clave

        self.reservar(
            orden,
            clave,
            [{
                "product_id": str(producto_id),
                "quantity": 7,
            }],
        )

        _liberar_mongo(
            f"{orden.usuario_id}:{clave}",
            "released",
            pago_descartado=True,
        )

        with self.assertRaises(ConflictoReserva):

            confirmar_reserva_mongo(
                orden,
                pago_verificado=True,
            )

        self.verificar_stock(
            producto_id,
            fisico=10,
            reservado=0,
            disponible=10,
        )

        print(
            "\nConfirmación de reserva liberada "
            "rechazada: CORRECTO"
        )

    # ==================================================
    # IMPEDIR LIBERACION DE RESERVAS CONFIRMADAS
    # ==================================================

    def test_no_liberar_reserva_confirmada(self):

        producto_id = self.crear_producto(10)

        orden = self.crear_orden(206, 1001)
        clave = self.crear_clave(orden)

        orden.idempotency_key = clave

        self.reservar(
            orden,
            clave,
            [{
                "product_id": str(producto_id),
                "quantity": 7,
            }],
        )

        confirmar_reserva_mongo(
            orden,
            pago_verificado=True,
        )

        with self.assertRaisesMessage(
            ConflictoReserva,
            "La reserva ya fue confirmada.",
        ):

            _liberar_mongo(
                f"{orden.usuario_id}:{clave}",
                "released",
                pago_descartado=True,
            )

        self.verificar_stock(
            producto_id,
            fisico=3,
            reservado=0,
            disponible=3,
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": f"{orden.usuario_id}:{clave}"
        })

        self.assertEqual(
            reserva["status"],
            "confirmed",
        )

        print("\nCancelación de reserva confirmada: BLOQUEADA")

    # ==================================================
    # RF-30: VENCIMIENTO SIN VERIFICAR PAGO
    # ==================================================

    def test_vencimiento_sin_pago_descartado(self):

        producto_id = self.crear_producto(10)

        orden = self.crear_orden(301, 1001)
        clave = self.crear_clave(orden)

        self.reservar(
            orden,
            clave,
            [{
                "product_id": str(producto_id),
                "quantity": 7,
            }],
        )

        reserva_id = f"{orden.usuario_id}:{clave}"

        inventory_reservations_collection.update_one(
            {"_id": reserva_id},
            {
                "$set": {
                    "expires_at": (
                        timezone.now()
                        - timedelta(minutes=1)
                    ),
                }
            },
        )

        with self.assertRaises(ConflictoReserva):

            _liberar_mongo(
                reserva_id,
                "expired",
            )

        self.verificar_stock(
            producto_id,
            fisico=10,
            reservado=7,
            disponible=3,
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": reserva_id
        })

        self.assertEqual(
            reserva["status"],
            "active",
        )

        print("\nVencimiento sin verificar pago: BLOQUEADO")

    # ==================================================
    # RF-30: VENCIMIENTO CON PAGO DESCARTADO
    # ==================================================

    def test_vencimiento_con_pago_descartado(self):

        producto_id = self.crear_producto(10)

        orden = self.crear_orden(302, 1001)
        clave = self.crear_clave(orden)

        self.reservar(
            orden,
            clave,
            [{
                "product_id": str(producto_id),
                "quantity": 7,
            }],
        )

        reserva_id = f"{orden.usuario_id}:{clave}"

        inventory_reservations_collection.update_one(
            {"_id": reserva_id},
            {
                "$set": {
                    "expires_at": (
                        timezone.now()
                        - timedelta(minutes=1)
                    ),
                }
            },
        )

        resultado = _liberar_mongo(
            reserva_id,
            "expired",
            pago_descartado=True,
        )

        self.assertEqual(
            resultado,
            orden.pk,
        )

        self.verificar_stock(
            producto_id,
            fisico=10,
            reservado=0,
            disponible=10,
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": reserva_id
        })

        self.assertEqual(
            reserva["status"],
            "expired",
        )

        resultado_repetido = _liberar_mongo(
            reserva_id,
            "expired",
            pago_descartado=True,
        )

        self.assertIsNone(resultado_repetido)

        self.verificar_stock(
            producto_id,
            fisico=10,
            reservado=0,
            disponible=10,
        )

        print("\nVencimiento seguro e idempotente: CORRECTO")

    # ==================================================
    # RF-30: IMPEDIR VENCIMIENTO ANTES DEL PLAZO
    # ==================================================

    def test_no_vencer_reserva_antes_del_plazo(self):

        producto_id = self.crear_producto(10)

        orden = self.crear_orden(303, 1001)
        clave = self.crear_clave(orden)

        self.reservar(
            orden,
            clave,
            [{
                "product_id": str(producto_id),
                "quantity": 7,
            }],
        )

        reserva_id = f"{orden.usuario_id}:{clave}"

        with self.assertRaises(ConflictoReserva):

            _liberar_mongo(
                reserva_id,
                "expired",
                pago_descartado=True,
            )

        self.verificar_stock(
            producto_id,
            fisico=10,
            reservado=7,
            disponible=3,
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": reserva_id
        })

        self.assertEqual(
            reserva["status"],
            "active",
        )

        print("\nVencimiento antes del plazo: BLOQUEADO")

    # ==================================================
    # RF-30: IMPEDIR CONFIRMAR RESERVA VENCIDA
    # ==================================================

    def test_no_confirmar_reserva_vencida(self):

        producto_id = self.crear_producto(10)

        orden = self.crear_orden(304, 1001)
        clave = self.crear_clave(orden)

        orden.idempotency_key = clave

        self.reservar(
            orden,
            clave,
            [{
                "product_id": str(producto_id),
                "quantity": 7,
            }],
        )

        reserva_id = f"{orden.usuario_id}:{clave}"

        inventory_reservations_collection.update_one(
            {"_id": reserva_id},
            {
                "$set": {
                    "expires_at": (
                        timezone.now()
                        - timedelta(minutes=1)
                    ),
                }
            },
        )

        _liberar_mongo(
            reserva_id,
            "expired",
            pago_descartado=True,
        )

        with self.assertRaises(ConflictoReserva):

            confirmar_reserva_mongo(
                orden,
                pago_verificado=True,
            )

        self.verificar_stock(
            producto_id,
            fisico=10,
            reservado=0,
            disponible=10,
        )

        print("\nConfirmación de reserva vencida: BLOQUEADA")

    # ==================================================
    # RF-30: CANCELACION CON PAGO DESCONOCIDO
    # ==================================================

    def test_cancelacion_sin_pago_descartado(self):

        producto_id = self.crear_producto(10)

        orden = self.crear_orden(401, 1001)
        clave = self.crear_clave(orden)

        self.reservar(
            orden,
            clave,
            [{
                "product_id": str(producto_id),
                "quantity": 7,
            }],
        )

        reserva_id = f"{orden.usuario_id}:{clave}"

        with self.assertRaisesMessage(
            ConflictoReserva,
            "Primero se debe verificar el estado del pago.",
        ):

            _liberar_mongo(
                reserva_id,
                "released",
            )

        self.verificar_stock(
            producto_id,
            fisico=10,
            reservado=7,
            disponible=3,
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": reserva_id
        })

        self.assertEqual(
            reserva["status"],
            "active",
        )

        print("\nCancelación con pago desconocido: BLOQUEADA")

    # ==================================================
    # CONCURRENCIA: CONFIRMACION Y CANCELACION
    # ==================================================

    def test_confirmacion_y_cancelacion_concurrentes(self):

        producto_id = self.crear_producto(10)

        orden = self.crear_orden(402, 1001)
        clave = self.crear_clave(orden)

        orden.idempotency_key = clave

        self.reservar(
            orden,
            clave,
            [{
                "product_id": str(producto_id),
                "quantity": 7,
            }],
        )

        reserva_id = f"{orden.usuario_id}:{clave}"

        barrera = Barrier(2, timeout=10)

        def confirmar():

            barrera.wait()

            try:

                confirmar_reserva_mongo(
                    orden,
                    pago_verificado=True,
                )

                return "confirmada"

            except ConflictoReserva:

                return "rechazada"

        def cancelar():

            barrera.wait()

            try:

                _liberar_mongo(
                    reserva_id,
                    "released",
                    pago_descartado=True,
                )

                return "liberada"

            except ConflictoReserva:

                return "rechazada"

        with ThreadPoolExecutor(max_workers=2) as executor:

            tarea_confirmar = executor.submit(confirmar)
            tarea_cancelar = executor.submit(cancelar)

            resultado_confirmar = tarea_confirmar.result()
            resultado_cancelar = tarea_cancelar.result()

        resultados = [
            resultado_confirmar,
            resultado_cancelar,
        ]

        self.assertEqual(
            resultados.count("rechazada"),
            1,
        )

        reserva = inventory_reservations_collection.find_one({
            "_id": reserva_id
        })

        if reserva["status"] == "confirmed":

            self.assertEqual(
                resultado_confirmar,
                "confirmada",
            )

            self.verificar_stock(
                producto_id,
                fisico=3,
                reservado=0,
                disponible=3,
            )

        else:

            self.assertEqual(
                reserva["status"],
                "released",
            )

            self.assertEqual(
                resultado_cancelar,
                "liberada",
            )

            self.verificar_stock(
                producto_id,
                fisico=10,
                reservado=0,
                disponible=10,
            )

        print("\nConfirmación y cancelación concurrentes")
        print(f"Confirmación: {resultado_confirmar}")
        print(f"Cancelación: {resultado_cancelar}")
        print("Transición única: CORRECTO")
