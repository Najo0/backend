from django.db.models.signals import post_migrate
from django.dispatch import receiver
from .models import StoredString

@receiver(post_migrate)
def populate_initial_data(sender, **kwargs):
    # Only run when this specific app's migrations finish
    if sender.name == "strings":
        if not StoredString.objects.exists():
            StoredString.objects.bulk_create([
                StoredString(name="qs-sub", value="En Nexo3D nos dedicamos a la impresión 3D y a la venta de filamentos, repuestos y equipos. Buscamos ofrecer soluciones para los proyectos de nuestros clientes"),
                StoredString(name="qs-a-a-titulo", value="Nuestra misión"),
                StoredString(name="qs-a-b-titulo", value="Nuestra visión"),
                StoredString(name="qs-a-a-texto", value="Ofrecer servicios de impresión 3D y productos de calidad, facilitando el desarrollo de proyectos y entregando soluciones a nuestros clientes."),
                StoredString(name="qs-a-b-texto", value="Ser una tienda reconocida en el área de impresión 3D, ofreciendo productos confiables y nuevas soluciones tecnológicas."),
                StoredString(name="qs-b-a-titulo", value="Impresión 3D"),
                StoredString(name="qs-b-b-titulo", value="Productos y repuestos"),
                StoredString(name="qs-b-c-titulo", value="Asesoría"),
                StoredString(name="qs-b-a-texto", value="Fabricamos piezas personalizadas según las necesidades de cada cliente."),
                StoredString(name="qs-b-b-texto", value="Ofrecemos filamentos, repuestos y equipos para impresión 3D."),
                StoredString(name="qs-b-c-texto", value="Ayudamos a elegir los materiales adecuados para cada proyecto."),

                StoredString(name="i-hero-titulo", value="Imagina. Diseña. Imprime."),
                StoredString(name="i-hero-subtitulo", value="Todo lo que necesitas para llevar tus ideas al mundo de la impresión 3D."),
                StoredString(name="i-hero-link", value="Explorar catálogo →"),
                StoredString(name="i-categorias", value="Explora nuestras categorías"),
                StoredString(name="i-productos", value="Productos destacados"),

                StoredString(name="i-hero-img", value="/src/assets/impresora.png"),

                StoredString(name="con-subtitulo", value="Si tiene alguna duda, reclamo o pedido que le gustaría mencionarnos, envíenos un mensaje a través del siguiente formulario."),
                StoredString(name="con-form-titulo", value="Contactanos."),
                StoredString(name="con-form-subtitulo", value="Por favor rellene el siguiente formulario:"),
            ])

        StoredString.objects.get_or_create(
            name="nexo3d-palette",
            defaults={"value": "default"},
        )
