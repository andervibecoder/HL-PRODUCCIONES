from threading import Thread


def post_worker_init(worker):
    from app import data, database, public_origin
    from lead_mail import delivery_loop, mail_config

    if mail_config():
        Thread(
            target=delivery_loop,
            args=(database, data, public_origin + "/admin/solicitudes", worker.log),
            daemon=True,
            name="lead-mail",
        ).start()
