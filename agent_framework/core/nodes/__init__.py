"""The node types: one module each, with a class that ``NodeExecutor`` inherits.

To add a type of ``schemas/common/enums.json``, write a module with a class derived from
``NodeBase`` that has a method ``_execute_<node_type>_node(node)``, which returns a
``NodeExecutionResult``, and add the class to the bases of ``NodeExecutor``.
"""
