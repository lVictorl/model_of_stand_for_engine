import time
import queue
import threading
from datatypes import BreakInMode, BreakInState, CriticalLimits
from controller import HighLevelController
from data_logger import DataLogger
from session_history import SessionHistory
from modbus_master_adapter import ModbusMasterAdapter
from modbus_slave_adapter import ModbusSlaveAdapter
from virtual_mcu import VirtualMCU
from gui import MainWindow, ActuatorWindow
from history_window import HistoryWindow
from fault_injection import FaultInjectionDialog


def on_connection_lost():
    """Callback, вызываемый мастером при потере связи с ведомым."""
    print("ПРЕДУПРЕЖДЕНИЕ: потеряна связь с контроллером!")
    # В реальном GUI можно вывести сообщение через root.after


def main():
    # ------------------ Очереди для Modbus-канала -----------------
    modbus_req_q = queue.Queue()
    modbus_resp_q = queue.Queue()
    mc_cmd_q = queue.Queue()          # внутренняя очередь команд для MCU

    # ------------------ Modbus-ведомый (Slave) ---------------------
    slave = ModbusSlaveAdapter(
        req_queue=modbus_req_q,
        resp_queue=modbus_resp_q,
        mc_cmd_queue=mc_cmd_q,
        slave_addr=1
    )
    slave_thread = threading.Thread(target=slave.run, daemon=True)
    slave_thread.start()

    # ------------------ Виртуальный MCU ----------------------------
    mcu = VirtualMCU(
        dt=0.02,
        mc_cmd_queue=mc_cmd_q,
        slave_adapter=slave,
        slave_id=1
    )
    mcu_thread = threading.Thread(target=mcu.run, daemon=True)
    mcu_thread.start()

    # ------------------ Modbus-мастер ------------------------------
    master = ModbusMasterAdapter(
        req_queue=modbus_req_q,
        resp_queue=modbus_resp_q,
        slave_ids=[1],
        on_connection_lost=on_connection_lost
    )
    master.start_watchdog()

    # ------------------ High-Level контроллер ----------------------
    controller = HighLevelController(transport=master, default_slave=1)

    # ------------------ Логгер и история ---------------------------
    data_logger = DataLogger()
    history = SessionHistory()

    # ------------------ Очередь для GUI ----------------------------
    telemetry_queue = queue.Queue()

    # Поток опроса телеметрии
    def poll_telemetry():
        while True:
            telemetry_dict = master.read_all_telemetry()
            for slave_id, tele in telemetry_dict.items():
                telemetry_queue.put(tele)
            time.sleep(0.05)

    poll_thread = threading.Thread(target=poll_telemetry, daemon=True)
    poll_thread.start()

    # ------------------ GUI ----------------------------------------
    root = MainWindow(controller, telemetry_queue, data_logger, history)

    # Окно актуаторов (передаём драйвер из виртуального MCU)
    actuator_win = ActuatorWindow(root, driver=mcu.actuator_driver)
    root.set_actuator_window(actuator_win)   # передаём ссылку
    # Для возможности открытия истории и инжектора из меню
    root.history_window_class = HistoryWindow
    root.fault_injection_class = FaultInjectionDialog

    # ------------------ Запуск главного цикла ----------------------
    try:
        root.mainloop()
    finally:
        # Остановка потоков
        mcu.stop()
        slave.stop()
        master.stop_watchdog()
        mcu_thread.join()
        slave_thread.join()
        poll_thread.join()


if __name__ == "__main__":
    main()
